from processador import Processador
from snapshot import SnapshotSimulacao
from historico import HistoricoSimulacao
from escalonador import ESCALONADORES


class Simulador:
    """
    O motor principal da simulação. É responsável por gerir o relógio global,
    ativar as tarefas nos momentos certos, chamar o escalonador e avançar os ticks.
    """
    def __init__(self, num_cpus, tarefas, escalonador):
        self.processadores = [Processador(i) for i in range(num_cpus)]
        self.escalonador = escalonador
        self.tarefas = tarefas
        self.fila_prontos = []       # Fila exclusiva de tarefas periódicas e servidores
        self.fila_aperiodicas = []   # Fila compartilhada de tarefas aperiódicas e esporádicas
        self.relogio = 0

        self.historico = HistoricoSimulacao()
        self._salvar_snapshot()

    def executar(self):
        while self.avancar():
            pass

    def avancar(self):
        snap = self.historico.refazer()
        if snap:
            self.restaurar_estado(snap)
            return True
        if self._terminou():
            return False
        self.tick()
        return True

    def restaurar_estado(self, snapshot):
        if snapshot:
            self.relogio = snapshot.relogio
            self.processadores, self.tarefas, self.fila_prontos, self.fila_aperiodicas = (
                snapshot.copiar_estado()
            )

    def _terminou(self):
        return all(t.estado == "TERMINADA" for t in self.tarefas)

    def tick(self):
        self._ativar_tarefas()
        self._verificar_deadlines()
        escolhidas, sorteadas = self._escolher()
        self._aplicar_decisao(escolhidas, sorteadas)
        self._executar_tick()

        self.relogio += 1
        self._salvar_snapshot()

    def _ativar_tarefas(self):
        for tcb in self.tarefas:
            if self._deve_ativar(tcb):
                if tcb.estado in ("PRONTA", "EXECUTANDO"):
                    tcb.adicionar_evento(
                        "ATIVACAO_IGNORADA", self.relogio, self.relogio
                    )
                else:
                    tcb.ativar_tarefa(self.relogio)
                    tcb.adicionar_evento("CHEGADA", self.relogio, self.relogio)

                    # Separa as filas conforme o tipo da tarefa
                    if tcb.tipo in ("APERIODICA", "ESPORADICA"):
                        self.fila_aperiodicas.append(tcb)
                    else:
                        self.fila_prontos.append(tcb)

    def _verificar_deadlines(self):
        for tcb in self.tarefas:
            if (
                tcb.estado in ("PRONTA", "EXECUTANDO")
                and self.relogio == tcb.deadline_absoluto
            ):
                tcb.adicionar_evento("DEADLINE_MISS", self.relogio, self.relogio)

    def _deve_ativar(self, tcb):
        if tcb.estado == "TERMINADA" or self.relogio < tcb.ingresso:
            return False

        if tcb.tipo == "APERIODICA":
            return self.relogio == tcb.ingresso

        if tcb.tipo == "ESPORADICA":
            return self.relogio in tcb.instantes_esporadicos

        if tcb.periodo > 0:
            return (self.relogio - tcb.ingresso) % tcb.periodo == 0

        return False

    def _escolher(self):
        em_execucao = [
            cpu.tarefa_atual
            for cpu in self.processadores
            if cpu.tarefa_atual is not None
        ]
        candidatas = self.fila_prontos + em_execucao
        return self.escalonador.selecionar(
            candidatas, len(self.processadores), self.relogio
        )

    def _aplicar_decisao(self, escolhidas, sorteadas):
        for cpu in self.processadores:
            if (
                cpu.tarefa_atual is not None
                and cpu.tarefa_atual not in escolhidas
            ):
                tcb = cpu.desalocar_tarefa()
                tcb.estado = "PRONTA"
                self.fila_prontos.append(tcb)

        novas = [t for t in escolhidas if t.estado != "EXECUTANDO"]

        for cpu in self.processadores:
            if cpu.tarefa_atual is None:
                if novas:
                    task = novas.pop(0)
                    cpu.alocar_tarefa(task)
                    self.fila_prontos.remove(task)
                else:
                    cpu.desligar()

            if cpu.tarefa_atual in sorteadas:
                cpu.tarefa_atual.adicionar_evento(
                    "SORTEIO", self.relogio, self.relogio, cpu.id
                )

    def _executar_tick(self):
        for cpu in self.processadores:
            tcb = cpu.tarefa_atual

            if tcb is None:
                cpu.tempo_desligado_acumulado += 1
                continue

            tcb.tempo_executado += 1
            tcb.adicionar_evento(
                "EXECUCAO", self.relogio, self.relogio + 1, cpu.id
            )

            if tcb.tempo_executado >= tcb.duracao:
                tcb.adicionar_evento("FIM", self.relogio + 1, self.relogio + 1)
                cpu.desalocar_tarefa()
                cpu.desligar()
                tcb.concluir_execucao()

    def _salvar_snapshot(self):
        snapshot = SnapshotSimulacao(
            relogio=self.relogio,
            processadores=self.processadores,
            tarefas=self.tarefas,
            fila_prontos=self.fila_prontos,
            fila_aperiodicas=self.fila_aperiodicas,
        )
        self.historico.salvar(snapshot)

    def modificar_tarefa_retroativa(self, tarefa_id, novas_propriedades):
        tcb = next((t for t in self.tarefas if str(t.id) == str(tarefa_id)), None)
        if tcb is None:
            return False

        for chave, valor in novas_propriedades.items():
            if hasattr(tcb, chave):
                setattr(tcb, chave, valor)

        if tcb.estado == "PRONTA":
            if tcb.tipo in ("APERIODICA", "ESPORADICA"):
                if tcb not in self.fila_aperiodicas:
                    self.fila_aperiodicas.append(tcb)
            elif tcb not in self.fila_prontos:
                self.fila_prontos.append(tcb)

        if "duracao" in novas_propriedades and tcb.tempo_executado >= tcb.duracao:
            tcb.tempo_executado = 0

        self.historico.invalidar_futuro_por_edicao()
        self.historico.substituir_atual(
            SnapshotSimulacao(
                self.relogio,
                self.processadores,
                self.tarefas,
                self.fila_prontos,
                self.fila_aperiodicas,
            )
        )
        return True

    def retroceder(self):
        snap = self.historico.desfazer()
        if snap is None:
            return False
        self.restaurar_estado(snap)
        return True

    def trocar_escalonador(self, nome):
        classe = ESCALONADORES.get(nome)
        if classe is None:
            return False, f"Algoritmo '{nome}' desconhecido."
        self.escalonador = classe()
        self.historico.invalidar_futuro_por_edicao()
        self.historico.substituir_atual(
            SnapshotSimulacao(
                self.relogio,
                self.processadores,
                self.tarefas,
                self.fila_prontos,
                self.fila_aperiodicas,
            )
        )
        return True, f"Algoritmo alterado para {nome}."