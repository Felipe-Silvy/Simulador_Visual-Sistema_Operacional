from admissao import avaliar, itens_de_carga, testar_carga
from escalonador import ESCALONADORES
from historico import HistoricoSimulacao
from processador import Processador
from servidores import obter_servidor
from snapshot import SnapshotSimulacao
from tcb import (ESTADOS_INSTANCIA_ATIVA, ESTADOS_SERVIDOR_ATIVO, ESTADOS_TERMINAIS,
                 LIMITE_INSTANCIAS)

LIMITE_TICKS_PADRAO = 10000   # Proteção contra simulações que nunca terminam


class Simulador:
    """
    Motor da simulação: relógio global, admissão de tarefas, ativações, servidores,
    escalonador, execução por tick e navegação no tempo (histórico).
    """

    def __init__(self, num_cpus, tarefas, escalonador, limite_ticks=LIMITE_TICKS_PADRAO):
        self.processadores = [Processador(i) for i in range(num_cpus)]
        self.escalonador = escalonador
        self.tarefas = tarefas
        self.fila_prontos = []        # Fila GLOBAL de periódicas prontas (servidores ficam fora dela)
        self.fila_aperiodicas = []    # Fila compartilhada de aperiódicas/esporádicas aguardando servidor
        self.relogio = 0
        self.limite_ticks = limite_ticks
        self.motivo_termino = ""
        self.mensagens = []           # Avisos de admissão etc. para a interface
        self.historico = HistoricoSimulacao()
        self._salvar_snapshot()

    # ------------------------------------------------------------ utilitários
    @property
    def nome_escalonador(self):
        return getattr(self.escalonador, "nome_politica", "RM")

    def coletar_mensagens(self):
        msgs, self.mensagens = self.mensagens, []
        return msgs

    def _servidores(self):
        return [t for t in self.tarefas if t.eh_servidor()]

    def _admitidas(self, excluir=None):
        # Tarefas já aceitas e ainda vivas (entram na análise de carga)
        return [t for t in self.tarefas
                if t is not excluir and t.estado not in ("NOVA", "REJEITADA", "TERMINADA")]

    def _buscar(self, tarefa_id):
        return next((t for t in self.tarefas if str(t.id) == str(tarefa_id)), None)

    # ------------------------------------------------------------ controle
    def executar(self):
        while self.avancar():
            pass

    def avancar(self):
        # Se já houve um futuro calculado (após retroceder), apenas o refaz
        snap = self.historico.refazer()
        if snap:
            self.restaurar_estado(snap)
            return True
        if self._terminou():
            self.motivo_termino = "Todas as tarefas terminaram."
            return False
        if self.relogio >= self.limite_ticks:
            self.motivo_termino = (f"Limite de {self.limite_ticks} ticks atingido: a simulação foi "
                                   "interrompida (há tarefas que não terminam, p.ex. suspensas).")
            return False
        self.tick()
        return True

    def retroceder(self):
        snap = self.historico.desfazer()
        if snap is None:
            return False
        self.restaurar_estado(snap)
        return True

    def restaurar_estado(self, snapshot):
        self.relogio = snapshot.relogio
        self.processadores, self.tarefas, self.fila_prontos, self.fila_aperiodicas = snapshot.copiar_estado()
        if snapshot.nome_escalonador != self.nome_escalonador:
            self.escalonador = ESCALONADORES[snapshot.nome_escalonador]()

    def _terminou(self):
        # Rejeitadas também são "fim de linha": nunca vão executar
        return all(t.estado in ESTADOS_TERMINAIS for t in self.tarefas)

    def _salvar_snapshot(self):
        self.historico.salvar(self._novo_snapshot())

    def _novo_snapshot(self):
        return SnapshotSimulacao(self.relogio, self.processadores, self.tarefas,
                                 self.fila_prontos, self.fila_aperiodicas, self.nome_escalonador)

    # ------------------------------------------------------------------ tick
    def tick(self):
        self._admitir_tarefas()
        self._ativar_tarefas()
        self._repor_capacidade_servidores()
        self._verificar_deadlines()
        self._distribuir_aperiodicas()
        self._registrar_suspensoes()
        escolhidas, sorteadas = self._escolher()
        self._aplicar_decisao(escolhidas, sorteadas)
        self._executar_tick()
        self._atualizar_estado_servidores()
        self._verificar_termino_servidores()
        self.relogio += 1
        self._salvar_snapshot()

    # ------------------------------------------------------------- admissão
    def _admitir_tarefas(self):
        """Teste de escalonabilidade no instante de criação de cada tarefa (req. B.3)."""
        novas = [t for t in self.tarefas if t.estado == "NOVA" and t.ingresso <= self.relogio]
        # Servidores primeiro: aperiódicas dependem deles para serem aceitas
        novas.sort(key=lambda t: 0 if t.eh_servidor() else (1 if t.tipo == "PERIODICA" else 2))
        for tcb in novas:
            pendentes = [t for t in self.tarefas
                         if t.eh_aperiodica_ou_esporadica() and t.estado in ESTADOS_INSTANCIA_ATIVA]
            ok, motivo, avisos = avaliar(tcb, self._admitidas(tcb), len(self.processadores),
                                         self.nome_escalonador, pendentes)
            if ok:
                tcb.estado = "AGUARDANDO"
                if tcb.eh_servidor():
                    obter_servidor(tcb).ao_admitir(tcb, self.relogio)
                for a in avisos:
                    self.mensagens.append(f"Tick {self.relogio} – '{tcb.id}' aceita, mas: {a}")
            else:
                tcb.estado = "REJEITADA"
                tcb.motivo_rejeicao = motivo
                tcb.adicionar_evento("REJEICAO", self.relogio, self.relogio)
                self.mensagens.append(f"Tick {self.relogio} – '{tcb.id}' REJEITADA: {motivo}.")

    # ------------------------------------------------------------ ativações
    def _deve_ativar(self, tcb):
        if tcb.estado in ("NOVA", "REJEITADA", "TERMINADA") or self.relogio < tcb.ingresso:
            return False
        if tcb.tipo == "APERIODICA":
            return self.relogio == tcb.ingresso
        if tcb.tipo == "ESPORADICA":
            return self.relogio in tcb.instantes_esporadicos
        return tcb.periodo > 0 and (self.relogio - tcb.ingresso) % tcb.periodo == 0

    def _ativar_instancia(self, tcb, chegada, registrar=True):
        tcb.ativar_tarefa(chegada)
        if registrar:
            tcb.adicionar_evento("CHEGADA", chegada, chegada)
        fila = self.fila_aperiodicas if tcb.eh_aperiodica_ou_esporadica() else self.fila_prontos
        if tcb not in fila:
            fila.append(tcb)

    def _ativar_tarefas(self):
        for tcb in self.tarefas:
            if tcb.eh_servidor() or not self._deve_ativar(tcb):
                continue
            if tcb.estado in ESTADOS_INSTANCIA_ATIVA:
                if tcb.tipo == "ESPORADICA":
                    # Não se perde ocorrência esporádica: ela espera a anterior terminar
                    tcb.chegadas_pendentes.append(self.relogio)
                    tcb.adicionar_evento("CHEGADA", self.relogio, self.relogio)
                else:
                    tcb.adicionar_evento("ATIVACAO_IGNORADA", self.relogio, self.relogio)
            else:
                self._ativar_instancia(tcb, self.relogio)
        # Servidores DEPOIS: assim o PS enxerga quem chegou neste mesmo tick
        self._ativar_servidores()

    def _ativar_servidores(self):
        for srv in self._servidores():
            if srv.estado not in ESTADOS_SERVIDOR_ATIVO and srv.estado != "SUSPENSA":
                continue
            politica = obter_servidor(srv)
            if politica.segundo_plano:
                if self.relogio == srv.ingresso:
                    srv.adicionar_evento("CHEGADA", self.relogio, self.relogio)
                continue
            if self.relogio >= srv.ingresso and (self.relogio - srv.ingresso) % srv.periodo == 0:
                srv.ativacoes_periodicas += 1
                srv.adicionar_evento("CHEGADA", self.relogio, self.relogio)
                if politica.ao_inicio_periodo(srv, self.relogio, self.fila_aperiodicas):
                    srv.adicionar_evento("REPOSICAO", self.relogio, self.relogio)

    def _repor_capacidade_servidores(self):
        for srv in self._servidores():
            if srv.estado in ESTADOS_SERVIDOR_ATIVO or srv.estado == "SUSPENSA":
                if obter_servidor(srv).repor(srv, self.relogio):
                    srv.adicionar_evento("REPOSICAO", self.relogio, self.relogio)

    def _verificar_deadlines(self):
        for tcb in self.tarefas:
            if tcb.eh_servidor() or tcb.estado not in ESTADOS_INSTANCIA_ATIVA:
                continue
            if not tcb.deadline_perdido and self.relogio >= tcb.deadline_absoluto:
                tcb.deadline_perdido = True
                tcb.adicionar_evento("DEADLINE_MISS", self.relogio, self.relogio)

    def _registrar_suspensoes(self):
        for tcb in self.tarefas:
            if tcb.estado == "SUSPENSA":
                tcb.adicionar_evento("SUSPENSAO", self.relogio, self.relogio + 1)

    # ------------------------------------------------- fila de aperiódicas
    def _proxima_aperiodica(self):
        # Política de atendimento: FIFO por chegada; desempate pelos critérios do req. A.4.3
        return min(self.fila_aperiodicas,
                   key=lambda t: (t.instante_ativacao, t.deadline_absoluto, t.ingresso, t.duracao))

    def _vincular(self, srv):
        # O servidor retira a tarefa da fila: ela fica inacessível a outros servidores (req. B.2.2)
        alvo = self._proxima_aperiodica()
        self.fila_aperiodicas.remove(alvo)
        srv.tarefa_servida = alvo

    def _distribuir_aperiodicas(self):
        servidores = [s for s in self._servidores() if s.estado in ESTADOS_SERVIDOR_ATIVO]
        # Mais prioritários primeiro; BS por último
        servidores.sort(key=lambda s: (obter_servidor(s).segundo_plano, self.escalonador.chave_completa(s)))
        for srv in servidores:
            if srv.tarefa_servida is None and self.fila_aperiodicas and obter_servidor(srv).pode_servir(srv):
                self._vincular(srv)

    # --------------------------------------------------------- escalonamento
    def _escolher(self):
        # Candidatas: periódicas prontas/em execução + servidores (não-BS) aptos a trabalhar
        em_execucao = [c.tarefa_atual for c in self.processadores
                       if c.tarefa_atual is not None and not c.tarefa_atual.eh_servidor()]
        servidores_aptos = [s for s in self._servidores()
                            if s.estado in ESTADOS_SERVIDOR_ATIVO
                            and not obter_servidor(s).segundo_plano
                            and obter_servidor(s).elegivel(s)]
        candidatas = self.fila_prontos + em_execucao + servidores_aptos
        return self.escalonador.selecionar(candidatas, len(self.processadores), self.relogio)

    def _aplicar_decisao(self, escolhidas, sorteadas):
        cpu_anterior = {str(c.tarefa_atual.id): c.id for c in self.processadores if c.tarefa_atual}

        # 1) Preempção de quem perdeu a CPU
        for cpu in self.processadores:
            atual = cpu.tarefa_atual
            if atual is not None and atual not in escolhidas:
                cpu.desalocar_tarefa()
                if not atual.eh_servidor():          # servidores nunca ficam em fila_prontos
                    atual.estado = "PRONTA"
                    if atual not in self.fila_prontos:
                        self.fila_prontos.append(atual)

        # 2) Aloca as recém-escolhidas nas CPUs livres
        novas = [t for t in escolhidas if t.cpu_atual is None]
        for cpu in self.processadores:
            if cpu.tarefa_atual is None and novas:
                tcb = novas.pop(0)
                cpu.alocar_tarefa(tcb)
                if tcb in self.fila_prontos:
                    self.fila_prontos.remove(tcb)
                if tcb in sorteadas:   # só marca sorteio quando a tarefa (re)começa a executar
                    tcb.adicionar_evento("SORTEIO", self.relogio, self.relogio, cpu.id)

        # 3) Background Servers ocupam as CPUs que sobraram
        self._alocar_background(cpu_anterior)

        # 4) CPU sem trabalho é desligada (req. A.1.2)
        for cpu in self.processadores:
            if cpu.tarefa_atual is None:
                cpu.desligar()

    def _alocar_background(self, cpu_anterior):
        livres = [c for c in self.processadores if c.tarefa_atual is None]
        for srv in self._servidores():
            if not livres:
                return
            politica = obter_servidor(srv)
            if politica.segundo_plano and srv.estado in ESTADOS_SERVIDOR_ATIVO and politica.elegivel(srv):
                preferida = cpu_anterior.get(str(srv.id))     # tenta manter a mesma CPU
                cpu = next((c for c in livres if c.id == preferida), livres[0])
                livres.remove(cpu)
                cpu.alocar_tarefa(srv)

    # -------------------------------------------------------------- execução
    def _executar_tick(self):
        t = self.relogio
        for cpu in self.processadores:
            tcb = cpu.tarefa_atual
            if tcb is None:
                cpu.tempo_desligado_acumulado += 1
                cpu.registrar_tick_desligado(t)
                continue
            if tcb.eh_servidor():
                self._executar_servidor(cpu, tcb)
                continue
            tcb.tempo_executado += 1
            tcb.adicionar_evento("EXECUCAO", t, t + 1, cpu.id)
            if tcb.tempo_executado >= tcb.duracao:
                tcb.adicionar_evento("FIM", t + 1, t + 1)
                cpu.desalocar_tarefa()
                cpu.desligar()
                tcb.concluir_execucao()

    def _executar_servidor(self, cpu, srv):
        t = self.relogio
        politica = obter_servidor(srv)
        alvo = srv.tarefa_servida
        if alvo is None:      # defensivo: servidor sem tarefa não ocupa CPU
            cpu.desalocar_tarefa()
            cpu.desligar()
            cpu.tempo_desligado_acumulado += 1
            cpu.registrar_tick_desligado(t)
            return

        # O servidor consome capacidade e a tarefa atendida progride: ambos aparecem no Gantt
        politica.consumir(srv, t)
        alvo.tempo_executado += 1
        srv.adicionar_evento("EXEC_SERVIDOR", t, t + 1, cpu.id, detalhe=alvo.id)
        alvo.adicionar_evento("EXEC_APERIODICA", t, t + 1, cpu.id, detalhe=srv.id)

        if alvo.tempo_executado >= alvo.duracao:
            alvo.adicionar_evento("FIM", t + 1, t + 1)
            srv.tarefa_servida = None
            alvo.concluir_execucao()
            # Esporádica com ocorrência acumulada: reativa já com a chegada original
            if alvo.estado == "AGUARDANDO" and alvo.chegadas_pendentes:
                self._ativar_instancia(alvo, alvo.chegadas_pendentes.pop(0), registrar=False)

        politica.apos_tick(srv, self.fila_aperiodicas, t + 1)

        # Continua com a próxima da fila, se ainda houver capacidade
        if srv.tarefa_servida is None and self.fila_aperiodicas and politica.pode_servir(srv):
            self._vincular(srv)
        if not politica.elegivel(srv):
            cpu.desalocar_tarefa()
            cpu.desligar()

    def _atualizar_estado_servidores(self):
        """Estado de servidor é derivado (CPU/capacidade/fila); recalculado ao fim de cada tick."""
        for srv in self._servidores():
            if srv.estado in ESTADOS_SERVIDOR_ATIVO:
                if srv.cpu_atual is not None:
                    srv.estado = "EXECUTANDO"
                elif obter_servidor(srv).elegivel(srv):
                    srv.estado = "PRONTA"
                else:
                    srv.estado = "AGUARDANDO"
            alvo = srv.tarefa_servida
            if alvo is not None:
                rodando = srv.estado == "EXECUTANDO"
                alvo.estado = "EXECUTANDO" if rodando else "PRONTA"
                alvo.cpu_atual = srv.cpu_atual if rodando else None

    def _verificar_termino_servidores(self):
        """
        Servidor termina quando não resta nenhuma aperiódica/esporádica (nem futura) e,
        exceto o BS, após LIMITE_INSTANCIAS períodos. Assim a simulação não acaba com
        trabalho aperiódico pendente.
        """
        ha_trabalho = any(t.eh_aperiodica_ou_esporadica() and t.estado not in ESTADOS_TERMINAIS
                          for t in self.tarefas)
        if ha_trabalho:
            return
        for srv in self._servidores():
            if srv.estado not in ESTADOS_SERVIDOR_ATIVO or srv.tarefa_servida is not None:
                continue
            if obter_servidor(srv).segundo_plano or srv.ativacoes_periodicas >= LIMITE_INSTANCIAS:
                self._remover_de_cpu(srv)
                srv.estado = "TERMINADA"

    # ------------------------------------------------- edição pelo usuário
    def _remover_de_cpu(self, tcb):
        for cpu in self.processadores:
            if cpu.tarefa_atual is tcb:
                cpu.desalocar_tarefa()
                cpu.desligar()

    def _remover_de_filas(self, tcb):
        if tcb in self.fila_prontos:
            self.fila_prontos.remove(tcb)
        if tcb in self.fila_aperiodicas:
            self.fila_aperiodicas.remove(tcb)
        for srv in self._servidores():      # se estava sendo atendida, o servidor a solta
            if srv.tarefa_servida is tcb:
                srv.tarefa_servida = None
                self._remover_de_cpu(srv)
        tcb.cpu_atual = None

    def _validar_estado(self, tcb, novo):
        """Devolve o motivo (texto) se a mudança de estado for inválida, ou None se for válida."""
        atual = tcb.estado
        if novo == atual:
            return None
        if novo not in ("AGUARDANDO", "PRONTA", "SUSPENSA", "TERMINADA"):
            return (f"O estado {novo} não pode ser definido manualmente: EXECUTANDO é decidido pelo "
                    "escalonador (depende de CPU livre) e NOVA/REJEITADA vêm do teste de escalonabilidade.")
        if atual in ("NOVA", "REJEITADA"):
            return f"A tarefa está {atual}: ainda não foi aceita pelo teste de escalonabilidade."
        if atual == "TERMINADA":
            return "A tarefa já terminou e não pode ser reativada."
        if tcb.eh_servidor():
            if novo == "PRONTA":
                return "O estado PRONTA de um servidor é calculado (capacidade + fila de aperiódicas)."
            if novo == "AGUARDANDO" and atual != "SUSPENSA":
                return "O estado de um servidor ativo é calculado automaticamente; só é possível retomá-lo da suspensão."
            return None
        if novo == "SUSPENSA" and atual not in ("PRONTA", "EXECUTANDO"):
            return "Só é possível suspender uma tarefa com instância ativa (PRONTA/EXECUTANDO)."
        if novo == "PRONTA" and atual == "EXECUTANDO" and tcb.eh_aperiodica_ou_esporadica():
            return "Tarefa aperiódica em execução via servidor: suspenda-a ou termine-a."
        if novo == "AGUARDANDO" and tcb.tipo == "APERIODICA" and atual in ESTADOS_INSTANCIA_ATIVA:
            return "Aperiódica executa uma única vez: descartá-la só é possível definindo TERMINADA."
        return None

    def _aplicar_estado(self, tcb, novo):
        atual = tcb.estado
        if novo == atual:
            return
        if novo == "SUSPENSA":
            self._remover_de_cpu(tcb)
            if not tcb.eh_servidor():
                self._remover_de_filas(tcb)
            tcb.estado = "SUSPENSA"
        elif novo == "PRONTA":
            if atual == "EXECUTANDO":                    # preempção manual (periódica)
                self._remover_de_cpu(tcb)
                tcb.estado = "PRONTA"
                self.fila_prontos.append(tcb)
            elif atual == "SUSPENSA":                    # retomada
                tcb.estado = "PRONTA"
                fila = self.fila_aperiodicas if tcb.eh_aperiodica_ou_esporadica() else self.fila_prontos
                fila.append(tcb)
            else:                                        # AGUARDANDO: ativação manual agora
                self._ativar_instancia(tcb, self.relogio)
        elif novo == "AGUARDANDO":
            if tcb.eh_servidor():
                tcb.estado = "AGUARDANDO"                # retomada do servidor
            else:                                        # descarta a instância corrente
                self._remover_de_cpu(tcb)
                self._remover_de_filas(tcb)
                tcb.estado = "AGUARDANDO"
                if tcb.tipo == "ESPORADICA":
                    tcb.abortar_ocorrencia()
                    if tcb.estado == "AGUARDANDO" and tcb.chegadas_pendentes:
                        self._ativar_instancia(tcb, tcb.chegadas_pendentes.pop(0), registrar=False)
        elif novo == "TERMINADA":
            if tcb.eh_servidor() and tcb.tarefa_servida is not None:
                devolvida = tcb.tarefa_servida          # não perde a aperiódica que atendia
                tcb.tarefa_servida = None
                devolvida.estado = "PRONTA"
                devolvida.cpu_atual = None
                self.fila_aperiodicas.append(devolvida)
            self._remover_de_cpu(tcb)
            self._remover_de_filas(tcb)
            tcb.estado = "TERMINADA"

    def modificar_tarefa_retroativa(self, tarefa_id, novas_propriedades):
        """
        Edita duração, prazo e/ou estado de uma tarefa no instante atual.
        Devolve (ok, mensagem); modificações sem sentido são recusadas com justificativa (req. A.3.4).
        """
        tcb = self._buscar(tarefa_id)
        if tcb is None:
            return False, f"A tarefa '{tarefa_id}' não existe."
        try:
            duracao = int(novas_propriedades.get("duracao", tcb.duracao))
            prazo = int(novas_propriedades.get("prazo", tcb.prazo))
        except (TypeError, ValueError):
            return False, "Duração e prazo devem ser números inteiros."
        novo_estado = novas_propriedades.get("estado", tcb.estado)

        if duracao < 1 or prazo < 1:
            return False, "Duração e prazo devem ser maiores ou iguais a 1."
        if not tcb.eh_servidor() and tcb.estado in ESTADOS_INSTANCIA_ATIVA and duracao <= tcb.tempo_executado:
            return False, (f"A nova duração ({duracao}) não excede o que a instância atual já executou "
                           f"({tcb.tempo_executado}). Para encerrá-la, defina o estado TERMINADA.")
        if tcb.eh_servidor() and tcb.tipo != "SERVIDOR_BS" and duracao > tcb.periodo:
            return False, f"A capacidade ({duracao}) não pode exceder o período do servidor ({tcb.periodo})."
        motivo = self._validar_estado(tcb, novo_estado)
        if motivo:
            return False, motivo

        # Alterar parâmetros de tarefa já aceita exige refazer o teste de escalonabilidade
        antigos = (tcb.duracao, tcb.prazo)
        mudou_parametro = antigos != (duracao, prazo)
        if mudou_parametro and tcb.estado not in ("NOVA", "REJEITADA", "TERMINADA"):
            tcb.duracao, tcb.prazo = duracao, prazo
            ok, msg = testar_carga(itens_de_carga(self._admitidas()), len(self.processadores),
                                   self.nome_escalonador)
            if not ok:
                tcb.duracao, tcb.prazo = antigos
                return False, f"Alteração recusada pelo teste de escalonabilidade: {msg}"
        tcb.duracao, tcb.prazo = duracao, prazo

        if tcb.eh_servidor():
            if tcb.tipo != "SERVIDOR_BS":
                tcb.capacidade_atual = min(tcb.capacidade_atual, tcb.duracao)
        elif tcb.estado in ESTADOS_INSTANCIA_ATIVA:
            # O novo prazo vale para a instância corrente (corrige limitação do Projeto A)
            tcb.deadline_absoluto = tcb.instante_ativacao + tcb.prazo
            if tcb.deadline_absoluto > self.relogio:
                tcb.deadline_perdido = False

        self._aplicar_estado(tcb, novo_estado)
        self._atualizar_estado_servidores()
        self._substituir_snapshot_atual()
        return True, f"Tarefa {tcb.id} atualizada."

    def adicionar_tarefa(self, tcb):
        """Cria uma tarefa durante a simulação; ela passa pelo teste de escalonabilidade ao entrar."""
        if self._buscar(tcb.id) is not None or any(str(t.id).upper() == tcb.id.upper() for t in self.tarefas):
            return False, f"Já existe uma tarefa com id '{tcb.id}'."
        nota = ""
        if tcb.ingresso < self.relogio:
            tcb.reajustar_ingresso(self.relogio)
            nota = f" O ingresso foi ajustado para o tick atual ({self.relogio})."
        tcb.estado = "NOVA"
        self.tarefas.append(tcb)
        self._substituir_snapshot_atual()
        return True, (f"Tarefa '{tcb.id}' criada; será submetida ao teste de escalonabilidade "
                      f"no tick {tcb.ingresso}.{nota}")

    def _substituir_snapshot_atual(self):
        # Qualquer edição invalida o futuro já calculado
        self.historico.invalidar_futuro_por_edicao()
        self.historico.substituir_atual(self._novo_snapshot())

    def trocar_escalonador(self, nome):
        classe = ESCALONADORES.get(str(nome).upper())
        if classe is None:
            return False, f"Algoritmo '{nome}' desconhecido."
        self.escalonador = classe()
        ok, msg = testar_carga(itens_de_carga(self._admitidas()), len(self.processadores), self.nome_escalonador)
        self._substituir_snapshot_atual()
        aviso = "" if ok else f" ATENÇÃO: o conjunto atual não passa no teste de escalonabilidade do {nome}: {msg}."
        return True, f"Algoritmo alterado para {nome}.{aviso}"
