import copy
import random

from admissao import (MOTIVO_GARANTIDA, avaliar, avaliar_edicao, itens_de_carga, testar_carga,
                      trabalho_pendente)
from escalonador import ESCALONADORES
from historico import HistoricoSimulacao
from leitor import DIGITOS_HEX, LeitorConfiguracao
from processador import Processador
from servidores import obter_servidor
from snapshot import SnapshotSimulacao
from tcb import (ESTADOS_INSTANCIA_ATIVA, ESTADOS_SERVIDOR_ATIVO, ESTADOS_TERMINAIS,
                 LIMITE_INSTANCIAS, SEM_PRAZO)

# Proteção contra simulações que nunca terminam (p.ex. tarefa suspensa para sempre): sem um
# teto, o laço "avançar até terminar" do modo de execução completa travaria a interface.
LIMITE_TICKS_PADRAO = 10000


class Simulador:
    """
    Motor da simulação: relógio global, admissão de tarefas, ativações, servidores,
    escalonador, execução por tick e navegação no tempo (histórico).

    O carregamento do arquivo NÃO executa o teste de escalonabilidade: o simulador nasce com as
    tarefas em estado NOVA e cada uma passa pelo teste no tick do seu ingresso (_admitir_tarefas).
    Assim um arquivo de sintaxe válida sempre carrega (req. A.3.3.7) e a justificativa de cada
    rejeição aparece no LOG da simulação, ligada ao instante em que aconteceu. Para o usuário não
    precisar procurar no log, `prever_admissao` faz o mesmo teste "a seco" logo após o
    carregamento e a interface mostra o resultado num aviso (cenários 6, 7 e 14 do checklist).
    """

    def __init__(self, num_cpus, tarefas, escalonador, limite_ticks=LIMITE_TICKS_PADRAO,
                 avisos_carga=(), quantum=1):
        """Monta o sistema: CPUs, tarefas, filas globais, histórico de snapshots e log. Nada é
        admitido aqui: cada tarefa passa pelo teste de escalonabilidade no seu ingresso (req.
        B.3)."""
        self.processadores = [Processador(i) for i in range(num_cpus)]
        # CPUs retiradas pelo usuário durante a simulação: continuam guardadas (com o instante da
        # remoção) só para o Gantt e o painel mostrarem o que elas fizeram antes de sair.
        self.processadores_removidos = []
        self.escalonador = escalonador
        # O quantum é lido do arquivo (req. A.3.3) e repassado ao escalonador. RM e EDF não o usam:
        # pelo critério 1 de desempate (req. A.4.3), ao fim de um quantum a tarefa que já executa
        # continuaria sendo a escolhida, então o quantum não muda nenhuma decisão. Ele fica
        # disponível (escalonador.quantum) para algoritmos de plugin que o usem (p.ex. Round-Robin).
        self.quantum = quantum
        self.escalonador.quantum = quantum
        self.tarefas = tarefas
        self.fila_prontos = []        # Fila GLOBAL de periódicas prontas (servidores ficam fora dela)
        self.fila_aperiodicas = []    # Fila compartilhada de aperiódicas/esporádicas aguardando servidor
        self.relogio = 0
        self.limite_ticks = limite_ticks
        self.motivo_termino = ""
        # Teste de escalonabilidade ligado (padrão). Desligado = "modo diagnóstico": o que seria
        # rejeitado é aceito com AVISO, para o usuário conseguir PROVOCAR perdas de prazo e ver o
        # marcador no Gantt (cenário 15). Com o teste ligado isso é impossível por construção.
        # É configuração da interface, não estado simulado, por isso não entra no snapshot.
        self.admissao_ativa = True
        # Log da simulação: (tick, nível, texto) com nível INFO | AVISO | ERRO. Fica no simulador
        # (e não na interface) para entrar nos snapshots: retroceder mostra o log daquele instante.
        self.log = []
        # Dados transitórios, refeitos a cada tick (por isso não entram no snapshot):
        #  * servidores que consumiram capacidade no tick em curso;
        #  * tarefas que o BS executava no tick anterior (desempate "quem já executava", req. A.4.3).
        self._servidores_executaram = set()
        self._executadas_pelo_bs = []
        # Cópias usadas para "olhar o futuro" (teste de aceitação por simulação antecipada e
        # previsão de admissão, ver _copia_para_previsao): não gravam snapshots e, no caso do teste
        # de aceitação, não abrem outra simulação antecipada dentro de si mesmas.
        self._sem_historico = False
        self._em_verificacao = False
        self._admitindo_no_tick = False
        self.historico = HistoricoSimulacao()
        self.registrar_log("INFO", f"Simulação carregada: {len(tarefas)} tarefa(s), "
                                   f"algoritmo {self.nome_escalonador}, {num_cpus} CPU(s), "
                                   f"quantum {quantum}.")
        for aviso in avisos_carga:
            self.registrar_log("AVISO", f"Arquivo de configuração: {aviso}")
        self._salvar_snapshot()

    # ------------------------------------------------------------ utilitários
    @property
    def nome_escalonador(self):
        """Nome do algoritmo ativo ('RM', 'EDF' ou de plugin), usado no teste de escalonabilidade e
        no status."""
        return getattr(self.escalonador, "nome_politica", "RM")

    def registrar_log(self, nivel, texto):
        """Acrescenta uma linha ao log da simulação com o tick atual (INFO, AVISO ou ERRO). O log
        faz parte do snapshot, então retroceder também volta o log."""
        self.log.append((self.relogio, nivel, texto))

    def _pendentes(self, tarefas=None, relogio=None):
        """
        Aperiódicas/esporádicas que formam a fila FIFO à frente de quem chega agora: instâncias em
        andamento E as já aceitas que chegam neste mesmo tick (ver admissao.trabalho_pendente).
        """
        tarefas = self.tarefas if tarefas is None else tarefas
        relogio = self.relogio if relogio is None else relogio
        return [t for t in tarefas if trabalho_pendente(t, relogio) > 0]

    def _servidores(self):
        """Lista as tarefas que são servidores (BS/PS/DS/SS)."""
        return [t for t in self.tarefas if t.eh_servidor()]

    def _admitidas(self, excluir=None, tarefas=None):
        # Tarefas já aceitas e ainda vivas (entram na análise de carga)
        tarefas = self.tarefas if tarefas is None else tarefas
        return [t for t in tarefas
                if t is not excluir and t.estado not in ("NOVA", "REJEITADA", "TERMINADA")]

    def _buscar(self, tarefa_id):
        """Procura uma tarefa pelo ID (comparando como texto, pois IDs são alfanuméricos)."""
        return next((t for t in self.tarefas if str(t.id) == str(tarefa_id)), None)

    # ------------------------------------------------------------ controle
    def executar(self):
        """Modo de execução completa (req. A.1.5b): avança sem intervenção até o fim."""
        while self.avancar():
            pass

    def avancar(self):
        # Se já houve um futuro calculado (após retroceder), apenas o refaz
        snap = self.historico.refazer()
        if snap:
            self.restaurar_estado(snap)
            return True
        if not self.tarefas:
            # Sistema criado vazio ("Novo sistema"): sem esta guarda, all([]) == True faria a
            # simulação "terminar" no tick 0 e gerar um Gantt vazio.
            self.motivo_termino = "Não há tarefas no sistema: adicione tarefas antes de avançar."
            return False
        if self._terminou():
            self.motivo_termino = self._resumo_final()
            return False
        if self.relogio >= self.limite_ticks:
            self.motivo_termino = (f"Limite de {self.limite_ticks} ticks atingido: a simulação foi "
                                   "interrompida (há tarefas que não terminam, p.ex. suspensas).")
            return False
        self.tick()
        return True

    def retroceder(self):
        """Volta um tick restaurando o snapshot anterior (req. A.1.5.2). Retorna False no tick
        inicial."""
        snap = self.historico.desfazer()
        if snap is None:
            return False
        self.restaurar_estado(snap)
        return True

    def _resumo_final(self):
        """Mensagem de fim de simulação: conta concluídas, rejeitadas e perdas de prazo, para o
        resultado ficar claro sem precisar olhar o log."""
        rejeitadas = [str(t.id) for t in self.tarefas if t.estado == "REJEITADA"]
        concluidas = len(self.tarefas) - len(rejeitadas)
        texto = f"Todas as tarefas terminaram ({concluidas} concluída(s)"
        if rejeitadas:
            texto += (f", {len(rejeitadas)} rejeitada(s) pelo teste de escalonabilidade: "
                      f"{', '.join(rejeitadas)} — veja o motivo no log")
        perdas = sum(1 for t in self.tarefas for e in t.historico_eventos if e.tipo == "DEADLINE_MISS")
        if perdas:
            texto += f"; {perdas} perda(s) de prazo marcada(s) no Gantt"
        return texto + ")."

    def restaurar_estado(self, snapshot):
        """Restaura um snapshot: relógio, CPUs, tarefas, filas, CPUs removidas, log e algoritmo.
        Tudo vem de cópias, para o snapshot guardado continuar intacto se o usuário retroceder
        de novo."""
        self.relogio = snapshot.relogio
        self.processadores, self.tarefas, self.fila_prontos, self.fila_aperiodicas = snapshot.copiar_estado()
        self.processadores_removidos = snapshot.copiar_removidos()
        self.log = list(snapshot.log)
        if snapshot.nome_escalonador != self.nome_escalonador:
            self.escalonador = ESCALONADORES[snapshot.nome_escalonador]()
            self.escalonador.quantum = self.quantum

    def _terminou(self):
        # Rejeitadas também são "fim de linha": nunca vão executar
        return all(t.estado in ESTADOS_TERMINAIS for t in self.tarefas)

    def _salvar_snapshot(self):
        """Guarda o estado atual no histórico (um snapshot por tick)."""
        self.historico.salvar(self._novo_snapshot())

    def _novo_snapshot(self):
        """Cria o snapshot do estado atual (cópia profunda feita dentro de SnapshotSimulacao)."""
        return SnapshotSimulacao(self.relogio, self.processadores, self.tarefas,
                                 self.fila_prontos, self.fila_aperiodicas, self.nome_escalonador,
                                 self.log, self.processadores_removidos)

    # ------------------------------------------------------------------ tick
    def tick(self):
        """
        Um tick do relógio. A ORDEM dos passos é parte da semântica:
          BS devolve a tarefa -> admissão -> ativações -> reposições -> prazos -> fila de
          aperiódicas -> escalonamento -> execução -> estado dos servidores -> relógio.
        O BS devolve primeiro para que o PS, no início do período, enxergue esse trabalho;
        admitir antes de ativar garante que só tarefa aceita chega à fila; repor capacidade
        antes de distribuir aperiódicas deixa o servidor usar a capacidade reposta no próprio tick;
        o relógio só avança no fim para que todos os eventos do tick levem o mesmo instante.
        """
        self._servidores_executaram = set()
        self._devolver_tarefas_do_bs()
        self._admitir_tarefas()
        self._resto_do_tick()

    def _resto_do_tick(self):
        """Passos do tick que vêm DEPOIS da admissão. Separado para o teste de aceitação por
        simulação antecipada continuar, numa cópia, o tick em que a admissão está acontecendo."""
        self._ativar_tarefas()
        self._repor_capacidade_servidores()
        self._verificar_deadlines()
        self._distribuir_aperiodicas()
        self._descartar_capacidade_ociosa()
        self._atualizar_aptidao_servidores()
        self._registrar_suspensoes()
        escolhidas, sorteadas = self._escolher()
        self._aplicar_decisao(escolhidas, sorteadas)
        self._executar_tick()
        self._atualizar_estado_servidores()
        self._verificar_termino_servidores()
        self.relogio += 1
        if not self._sem_historico:
            self._salvar_snapshot()

    # ------------------------------------------------------------- admissão
    @staticmethod
    def _ordem_admissao(t):
        """
        Ordem em que as tarefas de um mesmo tick passam pelo teste:
          1. servidores (aperiódicas dependem deles para serem aceitas);
          2. periódicas;
          3. aperiódicas/esporádicas NA MESMA ORDEM em que a fila de aperiódicas as atenderá
             (prazo, ingresso, duração: a chave de _proxima_aperiodica para chegadas simultâneas).
        O item 3 é o que torna correto somar ao backlog só as aceitas ANTES: cada candidata enxerga
        exatamente o trabalho que ficará à frente dela na fila.
        """
        if t.eh_servidor():
            return (0,)
        if t.tipo == "PERIODICA":
            return (1,)
        return (2, t.prazo, t.ingresso, t.duracao)

    def _decidir_admissao(self, tcb, tarefas=None, relogio=None):
        """
        Aplica o teste de escalonabilidade a `tcb` contra o conjunto `tarefas` (por padrão, o do
        simulador). Devolve (aceita, motivo, avisos, forcada); `forcada` indica que o teste
        REPROVOU, mas a tarefa foi aceita porque o usuário desligou o teste (modo diagnóstico).
        Função sem efeitos colaterais: serve à admissão real, à inserção manual e à previsão.
        """
        tarefas = self.tarefas if tarefas is None else tarefas
        relogio = self.relogio if relogio is None else relogio
        admitidas = self._admitidas(excluir=tcb, tarefas=tarefas)
        pendentes = [t for t in self._pendentes(tarefas, relogio) if t is not tcb]
        ok, motivo, avisos = avaliar(tcb, admitidas, len(self.processadores),
                                     self.nome_escalonador, pendentes, relogio)
        # Teste de aceitação por simulação antecipada: só na admissão REAL (conjunto e relógio do
        # próprio simulador) e nunca dentro de uma cópia que já é uma verificação.
        if tarefas is self.tarefas and relogio == self.relogio and not self._em_verificacao:
            ok, motivo, avisos = self._aceitacao_dinamica(tcb, ok, motivo, avisos, admitidas)
        if ok:
            return True, motivo, avisos, False
        # Mesmo no modo diagnóstico, aperiódica sem NENHUM servidor é recusada: ela nunca
        # executaria (só servidores atendem aperiódicas, req. B.1.1) e a simulação não terminaria.
        sem_servidor = tcb.eh_aperiodica_ou_esporadica() and not any(s.eh_servidor() for s in admitidas)
        if self.admissao_ativa or sem_servidor:
            return False, motivo, avisos, False
        return True, motivo, avisos, True

    # ------------------------------------------- teste de aceitação dinâmico
    def _aceitacao_dinamica(self, tcb, ok, motivo, avisos, admitidas):
        """
        Teste de aceitação "junto com as tarefas previamente garantidas" (cap. 2, seções 2.3 e
        2.8: "um teste de aceitação é necessário para verificar a escalonabilidade da tarefa
        aperiódica recém chegada junto com as tarefas previamente garantidas. Se o teste falha a
        tarefa aperiódica é descartada").

        Por que existe: o limite analítico de admissao.py, (ceil(W/Cs)+1)*Ts, vale para QUALQUER
        estado do servidor (pior caso: a tarefa chega logo depois de a capacidade acabar). Com
        prazos curtos, como no caso de teste do professor (prazo 2 a 5 num servidor de período
        10 ou 15), ele recusa tudo, mesmo quando o servidor está cheio e ocioso e a tarefa
        terminaria muito antes do prazo. Aqui o estado REAL é conhecido (capacidade de cada
        servidor, reposições agendadas, fila, CPUs), e o futuro das tarefas já aceitas é
        determinístico (periódicas, instantes das esporádicas e aperiódicas já admitidas). Então
        uma cópia do sistema é simulada até o último prazo a proteger:
          * a candidata ganha garantia se ela e TODAS as já garantidas cumprem o prazo;
          * qualquer candidata (inclusive periódica ou servidor) é recusada se fizer uma tarefa
            já garantida perder o prazo: a garantia dada antes é preservada.
        Periódicas e servidores com ingresso futuro entram na cópia e passam, no ingresso, pelo
        mesmo teste de carga da simulação real (assim um servidor criado depois pode atender a
        candidata). Aperiódicas/esporádicas ainda não admitidas ficam de fora: cada uma será
        testada no seu ingresso, já contando com as garantias dadas agora.
        Limites assumidos (pontos de defesa): edições manuais feitas depois mudam o futuro e não
        são cobertas (a edição tem sua própria verificação em admissao.avaliar_edicao); e um
        empate resolvido por SORTEIO (critério 5) pode cair diferente na simulação real.
        """
        tem_servidor = any(s.eh_servidor() for s in admitidas)
        quer_garantia = (tcb.eh_aperiodica_ou_esporadica() and tcb.prazo != SEM_PRAZO
                         and tem_servidor)
        garantida_pela_analise = ok and motivo.startswith(MOTIVO_GARANTIDA)
        # Só aperiódicas/esporádicas usam a simulação para serem ACEITAS: periódicas e servidores
        # continuam dependendo só da análise de carga (RM/EDF), que vale para sempre e não só até
        # um horizonte. Sem nenhum servidor a aperiódica nunca executaria: continua recusada.
        if tcb.eh_aperiodica_ou_esporadica() and tem_servidor and (
                not ok or (quer_garantia and not garantida_pela_analise)):
            perdas, fim = self._simular_antecipado(tcb, candidata_garantida=quer_garantia)
            if not perdas:
                avisos = [a for a in avisos if "BS" not in a] if quer_garantia else avisos
                if quer_garantia:
                    return True, (f"{MOTIVO_GARANTIDA} pelo teste de aceitação (simulação do estado "
                                  f"atual até t={fim}: ela e as já garantidas cumprem o prazo)"), avisos
                return True, (f"aperiódica sem prazo; pelo teste de aceitação (simulação do estado "
                              f"atual até t={fim}) as já garantidas continuam cumprindo o prazo"), avisos
            if not ok:
                return False, (f"{motivo}; e a simulação do estado atual confirma: "
                               f"{self._descrever_perdas(perdas, tcb)}"), avisos
        if ok and self._ha_garantias_a_proteger(tcb):
            perdas, _ = self._simular_antecipado(tcb, candidata_garantida=garantida_pela_analise)
            if perdas:
                return False, (f"pela simulação do estado atual, "
                               f"{self._descrever_perdas(perdas, tcb)}"), avisos
        return ok, motivo, avisos

    def _ha_garantias_a_proteger(self, tcb):
        """Há alguma aperiódica/esporádica garantida, com prazo, ainda por terminar?"""
        return any(t is not tcb and t.garantida and t.prazo != SEM_PRAZO
                   and t.estado not in ESTADOS_TERMINAIS for t in self.tarefas)

    @staticmethod
    def _descrever_perdas(perdas, tcb):
        """Texto da recusa a partir de [(id, instante da perda)]."""
        primeira = {}                     # só a primeira perda de cada tarefa, em ordem de tempo
        for tid, quando in sorted(perdas, key=lambda p: p[1]):
            primeira.setdefault(str(tid), quando)
        partes = []
        for tid, quando in primeira.items():
            quem = "ela mesma" if tid == str(tcb.id) else f"'{tid}' (já garantida)"
            partes.append(f"{quem} perderia o prazo em t={quando}")
        return "; ".join(partes)

    def _copia_para_previsao(self):
        """
        Cópia do simulador para olhar o futuro sem mexer no original. Filas, CPUs e tarefas são
        copiados JUNTOS (um único deepcopy) para continuarem apontando uns para os outros; o
        histórico de snapshots e o log não são copiados (não são necessários e seriam caros).
        """
        copia = copy.copy(self)
        (copia.processadores, copia.tarefas, copia.fila_prontos, copia.fila_aperiodicas,
         copia.processadores_removidos, copia._executadas_pelo_bs) = copy.deepcopy(
            (self.processadores, self.tarefas, self.fila_prontos, self.fila_aperiodicas,
             self.processadores_removidos, self._executadas_pelo_bs))
        copia._servidores_executaram = set(self._servidores_executaram)
        copia.escalonador = copy.copy(self.escalonador)
        copia.log = []
        copia.historico = HistoricoSimulacao()
        copia._sem_historico = True
        return copia

    def _simular_antecipado(self, tcb, candidata_garantida):
        """
        Roda, numa cópia, o futuro com a candidata aceita e devolve ([(id, instante)] das tarefas
        garantidas que perderiam o prazo, instante final verificado). Funciona tanto no meio do
        tick (chamado por _admitir_tarefas: a cópia termina o tick atual) quanto entre ticks
        (inserção manual).
        """
        estado_aleatorio = random.getstate()      # a cópia não pode alterar os sorteios reais
        try:
            copia = self._copia_para_previsao()
            copia._em_verificacao = True
            alvo = next((t for t in copia.tarefas if str(t.id) == str(tcb.id)), None)
            if alvo is None:                        # inserção manual: ainda não está na lista
                alvo = copy.deepcopy(tcb)
                copia.tarefas.append(alvo)
            for t in copia.tarefas:
                if t is alvo or t.estado != "NOVA":
                    continue
                # Periódica ou servidor que ENTRA DEPOIS (ingresso futuro) fica na cópia: no seu
                # ingresso ela passa, na própria cópia, pelo teste de carga RM/EDF, exatamente
                # como vai acontecer na simulação real. Sem isso, um servidor criado mais tarde
                # (Ps02 em t=5 no exemplo do professor) não era considerado, e a A01 (t=3, prazo 6),
                # que ele atende em 5->6, era recusada. Ela também não pode ser recusada depois
                # por causa da A01: a sua admissão real refaz esta simulação e vê o mesmo futuro.
                # Aperiódicas/esporádicas ainda não admitidas ficam de fora: cada uma é testada
                # no ingresso e pode ser recusada, então não se pode contar com elas.
                futura_de_carga = not t.eh_aperiodica_ou_esporadica() and t.ingresso > self.relogio
                if not futura_de_carga:
                    t.estado = "REJEITADA"
            copia._registrar_aceite(alvo, "", [], False)
            alvo.garantida = candidata_garantida
            protegidas = [t for t in copia.tarefas if t.garantida and t.prazo != SEM_PRAZO
                          and t.estado not in ESTADOS_TERMINAIS]
            if not protegidas:
                return [], copia.relogio
            horizonte = max(self._ultimo_prazo(t) for t in protegidas)
            perdas_antes = {id(t): self._contar_perdas(t) for t in protegidas}
            if self._admitindo_no_tick:            # chamado durante a admissão do tick atual
                copia._resto_do_tick()
            while (copia.relogio <= horizonte and copia.relogio < copia.limite_ticks
                   and not copia._terminou()):
                copia.tick()
            perdas = []
            for t in protegidas:
                novas = [e for e in t.historico_eventos if e.tipo == "DEADLINE_MISS"]
                for e in novas[perdas_antes[id(t)]:]:
                    perdas.append((t.id, e.tempo_inicio))
            return perdas, horizonte
        finally:
            random.setstate(estado_aleatorio)

    def _ultimo_prazo(self, t):
        """Último instante em que um prazo de `t` vence (instância atual ou ocorrências futuras)."""
        if t.estado in ESTADOS_INSTANCIA_ATIVA:
            fim = t.deadline_absoluto
        else:
            fim = max(t.ingresso, self.relogio) + t.prazo
        if t.tipo == "ESPORADICA":
            futuras = [x for x in t.instantes_esporadicos if x >= self.relogio]
            if futuras:
                fim = max(fim, max(futuras) + t.prazo)
        return fim

    @staticmethod
    def _contar_perdas(t):
        return sum(1 for e in t.historico_eventos if e.tipo == "DEADLINE_MISS")

    def _registrar_aceite(self, tcb, motivo, avisos, forcada):
        tcb.estado = "AGUARDANDO"      # a tarefa aceita já conta na análise da próxima da fila
        tcb.garantida = (tcb.eh_aperiodica_ou_esporadica() and not forcada
                         and motivo.startswith(MOTIVO_GARANTIDA))
        if tcb.eh_servidor():
            obter_servidor(tcb).ao_admitir(tcb, self.relogio)
        if forcada:
            self.registrar_log("AVISO", f"'{tcb.id}' aceita SEM GARANTIA (teste de escalonabilidade "
                                        f"desligado pelo usuário); o teste reprovaria: {motivo}.")
        else:
            self.registrar_log("INFO", f"'{tcb.id}' aceita: {motivo}.")
        for a in avisos:
            self.registrar_log("AVISO", f"'{tcb.id}' aceita, mas {a}.")

    def _registrar_rejeicao(self, tcb, motivo):
        # Rejeitada NÃO trava nada: vira estado terminal, ganha um marcador no Gantt e a
        # justificativa fica no TCB (motivo_rejeicao) e no log da simulação.
        tcb.estado = "REJEITADA"
        tcb.motivo_rejeicao = motivo
        tcb.adicionar_evento("REJEICAO", self.relogio, self.relogio)
        self.registrar_log("ERRO", f"'{tcb.id}' REJEITADA pelo teste de escalonabilidade: {motivo}.")

    def _admitir_tarefas(self):
        """Teste de escalonabilidade no instante de criação de cada tarefa (req. B.3)."""
        novas = [t for t in self.tarefas if t.estado == "NOVA" and t.ingresso <= self.relogio]
        novas.sort(key=self._ordem_admissao)
        self._admitindo_no_tick = True     # o teste de aceitação precisa terminar ESTE tick na cópia
        try:
            for tcb in novas:
                aceita, motivo, avisos, forcada = self._decidir_admissao(tcb)
                if aceita:
                    self._registrar_aceite(tcb, motivo, avisos, forcada)
                else:
                    self._registrar_rejeicao(tcb, motivo)
        finally:
            self._admitindo_no_tick = False

    def prever_admissao(self):
        """
        Previsão do teste de escalonabilidade para TODAS as tarefas ainda NOVAS, feita numa CÓPIA
        do simulador (não altera a simulação). Devolve [(id, ingresso, motivo)] das que seriam
        rejeitadas. Existe para o usuário ver as rejeições logo ao abrir o arquivo (cenário 14:
        "deve ser rejeitado antes de rodar"), sem perder a regra de admitir no ingresso (req. B.3).
        A cópia é simulada até o último ingresso, com a MESMA admissão da simulação real (inclusive
        o teste de aceitação por simulação antecipada, que depende do estado do sistema em cada
        instante); por isso a previsão coincide com o que vai acontecer, salvo edições manuais.
        """
        novas = [t for t in self.tarefas if t.estado == "NOVA"]
        if not novas:
            return []
        estado_aleatorio = random.getstate()
        try:
            copia = self._copia_para_previsao()
            ultimo = max(t.ingresso for t in novas)
            while copia.relogio <= ultimo and copia.relogio < copia.limite_ticks:
                copia.tick()
        finally:
            random.setstate(estado_aleatorio)
        ids = {str(t.id) for t in novas}
        rejeitadas = [(str(t.id), max(t.ingresso, self.relogio), t.motivo_rejeicao)
                      for t in copia.tarefas if str(t.id) in ids and t.estado == "REJEITADA"]
        return sorted(rejeitadas, key=lambda r: r[1])

    # ------------------------------------------------------------ ativações
    def _deve_ativar(self, tcb):
        if tcb.estado in ("NOVA", "REJEITADA", "TERMINADA") or self.relogio < tcb.ingresso:
            return False
        # Guarda explícita do req. A.4.4: periódica que já concluiu 10 execuções nunca é reativada,
        # nem por um caminho que deixe o estado diferente de TERMINADA (edição manual, histórico).
        if tcb.atingiu_limite_execucoes():
            return False
        if tcb.tipo == "APERIODICA":
            return self.relogio == tcb.ingresso
        if tcb.tipo == "ESPORADICA":
            return self.relogio in tcb.instantes_esporadicos
        return (tcb.periodo > 0 and self.relogio >= tcb.inicio_periodos
                and (self.relogio - tcb.inicio_periodos) % tcb.periodo == 0)

    def _ativar_instancia(self, tcb, chegada, registrar=True):
        """Ativa uma nova instância: marca CHEGADA no Gantt e coloca na fila certa. Periódicas vão
        para a fila de prontas; aperiódicas e esporádicas vão para a fila global de aperiódicas,
        de onde só servidores as tiram (req. B.1.1)."""
        tcb.ativar_tarefa(chegada)
        if registrar:
            tcb.adicionar_evento("CHEGADA", chegada, chegada)
        fila = self.fila_aperiodicas if tcb.eh_aperiodica_ou_esporadica() else self.fila_prontos
        if tcb not in fila:
            fila.append(tcb)

    def _ativar_tarefas(self):
        # Periódicas/aperiódicas/esporádicas primeiro, servidores depois (ver o fim do método).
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
        # Servidores DEPOIS: assim o PS enxerga quem chegou neste mesmo tick. Se ele fosse ativado
        # antes, uma aperiódica que chega exatamente no início do período só seria vista no
        # período seguinte, e o PS perderia capacidade que, pela regra, deveria receber.
        self._ativar_servidores()

    def _ativar_servidores(self):
        """Início de período dos servidores. Confere o prazo do período que terminou, renova prazo
        e capacidade conforme o tipo (PS/DS/SS) e marca a chegada no Gantt. O BS não tem
        período: só marca a chegada no ingresso."""
        for srv in self._servidores():
            if srv.estado not in ESTADOS_SERVIDOR_ATIVO and srv.estado != "SUSPENSA":
                continue
            politica = obter_servidor(srv)
            if politica.segundo_plano:
                if self.relogio == srv.ingresso:
                    srv.adicionar_evento("CHEGADA", self.relogio, self.relogio)
                continue
            if (self.relogio >= srv.inicio_periodos
                    and (self.relogio - srv.inicio_periodos) % srv.periodo == 0):
                # O prazo do período que ACABA é conferido antes de ser substituído pelo novo;
                # sem isto, com prazo == período, a perda nunca seria vista (o novo período
                # sobrescreveria o prazo no mesmo tick em que ele vence).
                self._checar_prazo_servidor(srv)
                srv.ativacoes_periodicas += 1
                srv.instante_ativacao = self.relogio    # base do período (edição do período)
                srv.adicionar_evento("CHEGADA", self.relogio, self.relogio)
                if politica.ao_inicio_periodo(srv, self.relogio, self.fila_aperiodicas):
                    srv.adicionar_evento("REPOSICAO", self.relogio, self.relogio)

    def _repor_capacidade_servidores(self):
        """Aplica as reposições de capacidade devidas (relevante no SS) e marca REPOSICAO no Gantt."""
        for srv in self._servidores():
            if srv.estado in ESTADOS_SERVIDOR_ATIVO or srv.estado == "SUSPENSA":
                if obter_servidor(srv).repor(srv, self.relogio):
                    srv.adicionar_evento("REPOSICAO", self.relogio, self.relogio)

    def _descartar_capacidade_ociosa(self):
        """Polling Server: capacidade que sobrou sem trabalho a atender é descartada na hora."""
        for srv in self._servidores():
            if srv.estado in ESTADOS_SERVIDOR_ATIVO:
                obter_servidor(srv).descartar_se_ociosa(srv, self.fila_aperiodicas, self.relogio)

    def _atualizar_aptidao_servidores(self):
        """
        Marca o instante em que cada servidor (não-BS) fica apto a executar, isto é, passa a ter
        tarefa a atender E capacidade, e avisa a política quando ele fica apto e quando deixa de
        estar. O Sporadic Server usa esses dois momentos para abrir e fechar o seu "intervalo
        ativo" (base das reposições, figura 2.17 do capítulo) e conta o prazo próprio a partir de
        apto_desde. Fica em None enquanto o servidor não está apto.
        """
        for srv in self._servidores():
            politica = obter_servidor(srv)
            apto = (srv.estado in ESTADOS_SERVIDOR_ATIVO and not politica.segundo_plano
                    and politica.elegivel(srv))
            if apto and srv.apto_desde is None:
                srv.apto_desde = self.relogio
                politica.ao_ficar_apto(srv, self.relogio)
            elif not apto:
                if srv.apto_desde is not None or srv.inicio_ocupacao is not None:
                    politica.ao_deixar_apto(srv, self.relogio)    # SS: fecha o intervalo ativo
                srv.apto_desde = None

    def _checar_prazo_servidor(self, srv):
        """Marca DEADLINE_MISS na linha do servidor que não entregou a capacidade no prazo."""
        if obter_servidor(srv).perdeu_prazo(srv, self.relogio, self.fila_aperiodicas):
            srv.deadline_perdido = True
            alvo = srv.tarefa_servida
            srv.adicionar_evento("DEADLINE_MISS", self.relogio, self.relogio,
                                 detalhe=alvo.id if alvo is not None else None)

    def _verificar_deadlines(self):
        # A perda de prazo é só marcada: a tarefa continua executando até completar a duração
        # (req. A.3.3, campo "prazo"; cenário 15).
        for tcb in self.tarefas:
            if tcb.eh_servidor():
                if tcb.estado in ESTADOS_SERVIDOR_ATIVO or tcb.estado == "SUSPENSA":
                    self._checar_prazo_servidor(tcb)
                continue
            if tcb.estado not in ESTADOS_INSTANCIA_ATIVA:
                continue
            if not tcb.deadline_perdido and self.relogio >= tcb.deadline_absoluto:
                tcb.deadline_perdido = True
                tcb.adicionar_evento("DEADLINE_MISS", self.relogio, self.relogio)

    def _registrar_suspensoes(self):
        """Marca no Gantt cada tick em que uma tarefa está suspensa (preto pontilhado, req. A.2.1)."""
        for tcb in self.tarefas:
            if tcb.estado == "SUSPENSA":
                tcb.adicionar_evento("SUSPENSAO", self.relogio, self.relogio + 1)

    # ------------------------------------------------- fila de aperiódicas
    def _proxima_aperiodica(self):
        """
        Política de atendimento da fila (cap. 2, seção 2.8.2, e orientação do professor): tarefa
        COM prazo é escolhida por EDF (menor deadline absoluto primeiro); tarefa SEM prazo
        (deadline infinito) fica depois de todas as que têm prazo e, entre si, em FIFO (ordem
        de chegada). Desempates restantes pelo req. A.4.3: (1) a que executava no tick anterior
        (só acontece com a tarefa que o BS devolveu), depois a ordem de chegada, (3) ingresso,
        (4) duração e (5) SORTEIO, com marcador no Gantt quando ela começar a executar.
        A escolha é NÃO preemptiva dentro do servidor: a tarefa capturada continua com ele até
        terminar, mesmo sem CPU ou sem capacidade (resposta do professor: "Sim, continua presa").
        Uma tarefa de prazo menor que chega depois passa à frente apenas das que ainda estão NA
        FILA; o teste de admissão confere que as que foram ultrapassadas continuam garantidas
        (admissao._protege_ultrapassadas).
        """
        def chave(t):
            """Chave de ordenação da fila de aperiódicas: EDF (deadline absoluto; sem prazo =
            infinito, logo por último) e FIFO por chegada como desempate e entre as sem prazo.
            Empate restante é resolvido por sorteio com ícone no Gantt."""
            executava = any(t is x for x in self._executadas_pelo_bs)
            return (t.deadline_absoluto, 0 if executava else 1, t.instante_ativacao, t.ingresso, t.duracao)
        menor = min(chave(t) for t in self.fila_aperiodicas)
        empatadas = [t for t in self.fila_aperiodicas if chave(t) == menor]
        alvo = random.choice(empatadas) if len(empatadas) > 1 else empatadas[0]
        alvo.sorteio_pendente = len(empatadas) > 1
        return alvo

    def _vincular(self, srv):
        # O servidor retira a tarefa da fila: ela fica inacessível a outros servidores (req. B.2.2).
        # Retirar já na escolha (e não só ao executar) evita que dois servidores "disputem" a
        # mesma tarefa e a executem duas vezes ao mesmo tempo.
        alvo = self._proxima_aperiodica()
        self.fila_aperiodicas.remove(alvo)
        srv.tarefa_servida = alvo

    def _devolver_tarefas_do_bs(self):
        """
        O Background Server NÃO retém tarefa de um tick para o outro: no início de cada tick ele
        devolve à fila (com o instante de chegada original, logo na mesma posição FIFO) a tarefa
        que executava, e só volta a pegá-la se sobrar CPU ociosa (_alocar_background).

        Motivo (bug encontrado na auditoria): antes o BS capturava a aperiódica e a segurava mesmo
        sem CPU. Uma aperiódica aceita COM garantia pelo PS/DS/SS ficava presa no BS, invisível
        aos servidores com capacidade, e perdia o prazo (reproduzido: A1 com prazo 21 terminando
        em t=50 enquanto aperiódicas que chegaram depois eram atendidas pelo PS). O BS não tem
        capacidade a reservar; a fila, sim, é que precisa continuar acessível aos demais.
        """
        self._executadas_pelo_bs = []
        for srv in self._servidores():
            if obter_servidor(srv).segundo_plano and srv.tarefa_servida is not None:
                alvo = srv.tarefa_servida
                srv.tarefa_servida = None
                ultimo = alvo.historico_eventos[-1] if alvo.historico_eventos else None
                if ultimo and ultimo.tipo == "EXEC_APERIODICA" and ultimo.tempo_inicio == self.relogio - 1:
                    self._executadas_pelo_bs.append(alvo)    # executou mesmo no tick anterior
                alvo.cpu_atual = None
                if alvo.estado == "EXECUTANDO":
                    alvo.estado = "PRONTA"
                if alvo not in self.fila_aperiodicas:
                    self.fila_aperiodicas.append(alvo)

    def _distribuir_aperiodicas(self):
        # Só servidores com capacidade (PS/DS/SS) capturam aqui, em ordem de prioridade. O BS pega
        # o que sobrou apenas quando houver CPU ociosa, em _alocar_background.
        servidores = [s for s in self._servidores()
                      if s.estado in ESTADOS_SERVIDOR_ATIVO and not obter_servidor(s).segundo_plano]
        servidores.sort(key=self.escalonador.chave_completa)
        for srv in servidores:
            if srv.tarefa_servida is None and self.fila_aperiodicas and obter_servidor(srv).pode_servir(srv):
                self._vincular(srv)

    # --------------------------------------------------------- escalonamento
    def _escolher(self):
        # Candidatas: periódicas prontas/em execução + servidores (não-BS) aptos a trabalhar.
        # Quem já está em execução entra de novo na disputa porque o escalonador é PREEMPTIVO:
        # a cada tick ele reavalia todos, e a preferência por quem já está na CPU vem do
        # desempate (req. A.4.3), não de excluir os demais da escolha.
        em_execucao = [c.tarefa_atual for c in self.processadores
                       if c.tarefa_atual is not None and not c.tarefa_atual.eh_servidor()]
        servidores_aptos = [s for s in self._servidores()
                            if s.estado in ESTADOS_SERVIDOR_ATIVO
                            and not obter_servidor(s).segundo_plano
                            and obter_servidor(s).elegivel(s)]
        candidatas = self.fila_prontos + em_execucao + servidores_aptos
        return self.escalonador.selecionar(candidatas, len(self.processadores), self.relogio)

    def _aplicar_decisao(self, escolhidas, sorteadas):
        """Aplica a decisão do escalonador: preempta quem perdeu a CPU, aloca as escolhidas
        tentando manter cada uma na mesma CPU (evita migração desnecessária) e marca o sorteio
        quando houve empate (req. A.4.3)."""
        cpu_anterior = {str(c.tarefa_atual.id): c.id for c in self.processadores if c.tarefa_atual}

        # 1) Preempção de quem perdeu a CPU (feita antes de alocar, para liberar as CPUs que
        #    as recém-escolhidas vão ocupar)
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

        # 3) Background Servers ocupam as CPUs que sobraram: depois de todos os demais, porque o BS
        #    não tem prioridade e só pode usar o que ficaria ocioso (req. B.2, "background")
        self._alocar_background(cpu_anterior)

        # 4) CPU sem trabalho é desligada (req. A.1.2)
        for cpu in self.processadores:
            if cpu.tarefa_atual is None:
                cpu.desligar()

    def _alocar_background(self, cpu_anterior):
        """O BS só usa CPUs que ficaram livres depois das periódicas e dos outros servidores. Ele
        nunca tira tempo delas (cenário 10)."""
        livres = [c for c in self.processadores if c.tarefa_atual is None]
        for srv in self._servidores():
            if not livres:
                return
            politica = obter_servidor(srv)
            if not politica.segundo_plano or srv.estado not in ESTADOS_SERVIDOR_ATIVO:
                continue
            # O BS só captura a cabeça da fila AGORA, que existe CPU ociosa para executá-la
            if srv.tarefa_servida is None and self.fila_aperiodicas:
                self._vincular(srv)
            if politica.elegivel(srv):
                preferida = cpu_anterior.get(str(srv.id))     # tenta manter a mesma CPU
                cpu = next((c for c in livres if c.id == preferida), livres[0])
                livres.remove(cpu)
                cpu.alocar_tarefa(srv)

    # -------------------------------------------------------------- execução
    def _executar_tick(self):
        # Executa 1 tick em cada CPU. Os eventos levam [t, t+1) e o FIM leva t+1: assim o Gantt
        # marca o término no instante exato em que a tarefa acaba (req. A.2.2).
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
        """Executa um tick de servidor: consome a capacidade, faz a tarefa atendida progredir e
        desenha os dois no Gantt (servidor hachurado, tarefa tracejada, req. B.4). Ao terminar a
        tarefa ou a capacidade, solta a CPU."""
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
        self._servidores_executaram.add(srv.id)
        politica.consumir(srv, t)
        alvo.tempo_executado += 1
        if alvo.sorteio_pendente:     # escolhida na fila por sorteio: marca quando (re)começa
            alvo.sorteio_pendente = False
            alvo.adicionar_evento("SORTEIO", t, t, cpu.id)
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
        """
        Estado de servidor é derivado (CPU/capacidade/fila); recalculado ao fim de cada tick.
        Derivar em vez de manter "à mão" evita estados contraditórios (p.ex. EXECUTANDO sem CPU)
        depois de preempções, esgotamento de capacidade ou edições manuais.
        """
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
        trabalho aperiódico pendente. O limite de LIMITE_INSTANCIAS períodos replica, para os
        servidores (que são periódicos "por definição"), a regra do req. A.4.4: ela só existe para
        a simulação terminar.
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
        """Tira uma tarefa de todas as filas e, se um servidor a atendia, desfaz o vínculo e libera
        a CPU. Usado em suspensão e edição."""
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
        """
        Devolve o motivo (texto) se a mudança de estado for inválida, ou None se for válida.
        Recusar com justificativa (req. A.3.4) em vez de aplicar "do jeito que dá" mantém o
        estado coerente: EXECUTANDO, por exemplo, só o escalonador pode decidir.
        """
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
        """Aplica a mudança manual de estado (req. A.3.4), mantendo filas e CPUs coerentes.
        Transições sem sentido são recusadas antes, em modificar_tarefa_retroativa."""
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

    def _validar_periodo(self, tcb, periodo, duracao):
        """Motivo (texto) se o novo período não puder ser aplicado a `tcb`, ou None."""
        if periodo == tcb.periodo:
            return None
        if tcb.tipo == "SERVIDOR_BS":
            return "O Background Server não usa período (só executa em CPU ociosa)."
        if tcb.tipo == "APERIODICA":
            return ("Aperiódica tem período 0 por definição (req. B.1.2); mudar o período mudaria o "
                    "tipo da tarefa. Crie uma nova tarefa periódica, se for o caso.")
        if tcb.tipo == "ESPORADICA":
            if periodo >= 0:
                return "Esporádica tem período negativo (|período| = intervalo mínimo, req. B.1.3)."
            if tcb.estado != "NOVA":
                return ("O intervalo mínimo da esporádica já foi usado para validar e admitir as "
                        "ocorrências; só pode ser alterado antes do ingresso da tarefa.")
            _, erros = LeitorConfiguracao()._ler_instantes_esporadica(tcb.eventos, abs(periodo))
            return "; ".join(erros) if erros else None
        # periódica ou servidor PS/DS/SS
        if periodo < 1:
            return ("O período de uma tarefa periódica/servidor deve ser >= 1 (0 = aperiódica e "
                    "negativo = esporádica mudariam o tipo da tarefa).")
        if tcb.eh_servidor() and duracao > periodo:
            return f"A capacidade ({duracao}) não pode exceder o período do servidor ({periodo})."
        return None

    def modificar_tarefa_retroativa(self, tarefa_id, novas_propriedades):
        """
        Edita parâmetros (duração/capacidade, prazo, período, ingresso, cor) e/ou o estado de uma
        tarefa no instante atual (req. A.1.5.2 e A.3.4). Devolve (ok, mensagem); modificações sem
        sentido são recusadas com justificativa e NADA é alterado nesse caso.
        """
        tcb = self._buscar(tarefa_id)
        if tcb is None:
            return False, f"A tarefa '{tarefa_id}' não existe."
        try:
            duracao = int(novas_propriedades.get("duracao", tcb.duracao))
            # Aperiódica sem prazo guarda SEM_PRAZO (infinito): int(inf) estoura OverflowError.
            # Enquanto o usuário não informar um prazo novo, o "sem prazo" é preservado.
            if "prazo" in novas_propriedades:
                prazo = int(novas_propriedades["prazo"])
            else:
                prazo = tcb.prazo if tcb.prazo == SEM_PRAZO else int(tcb.prazo)
            periodo = int(novas_propriedades.get("periodo", tcb.periodo))
            ingresso = int(novas_propriedades.get("ingresso", tcb.ingresso))
        except (TypeError, ValueError):
            return False, "Duração, prazo, período e ingresso devem ser números inteiros."
        cor = str(novas_propriedades.get("cor", tcb.cor)).lstrip("#").upper()
        novo_estado = novas_propriedades.get("estado", tcb.estado)

        if len(cor) != 6 or any(c not in DIGITOS_HEX for c in cor):
            return False, f"Cor '{cor}' inválida: use 6 dígitos hexadecimais (ex.: F0E0D0)."
        if duracao < 1 or prazo < 1:
            return False, "Duração e prazo devem ser maiores ou iguais a 1."
        if ingresso != tcb.ingresso:
            if tcb.estado != "NOVA":
                return False, ("O ingresso só pode ser alterado antes de a tarefa entrar no sistema: "
                               f"'{tcb.id}' já ingressou (estado {tcb.estado}).")
            if ingresso < self.relogio:
                return False, (f"Ingresso {ingresso} está no passado (tick atual {self.relogio}): "
                               "não é possível criar a tarefa num instante que já foi simulado.")
        if not tcb.eh_servidor() and tcb.estado in ESTADOS_INSTANCIA_ATIVA and duracao <= tcb.tempo_executado:
            return False, (f"A nova duração ({duracao}) não excede o que a instância atual já executou "
                           f"({tcb.tempo_executado}). Para encerrá-la, defina o estado TERMINADA.")
        if tcb.eh_servidor() and tcb.tipo != "SERVIDOR_BS" and duracao > periodo:
            return False, f"A capacidade ({duracao}) não pode exceder o período do servidor ({periodo})."
        motivo = self._validar_periodo(tcb, periodo, duracao)
        if motivo:
            return False, motivo
        motivo = self._validar_estado(tcb, novo_estado)
        if motivo:
            return False, motivo

        # Alterar parâmetros de tarefa já aceita exige refazer o teste de escalonabilidade para
        # QUALQUER tipo (periódica, servidor, aperiódica ou esporádica), senão a edição manual
        # seria um jeito de contornar a garantia dada na admissão (req. B.3). Para servidores,
        # a revalidação cobre também as aperiódicas/esporádicas que dependem dele.
        antigos = (tcb.duracao, tcb.prazo, tcb.periodo)
        mudou_parametro = antigos != (duracao, prazo, periodo)
        aviso_forcado = ""
        if mudou_parametro and tcb.estado not in ("NOVA", "REJEITADA", "TERMINADA"):
            tcb.duracao, tcb.prazo, tcb.periodo = duracao, prazo, periodo   # provisório, para testar
            ok, msg = avaliar_edicao(tcb, self._admitidas(), self._pendentes(),
                                     len(self.processadores), self.nome_escalonador, self.relogio)
            if not ok:
                if self.admissao_ativa:
                    tcb.duracao, tcb.prazo, tcb.periodo = antigos   # desfaz: nada fica pela metade
                    return False, f"Alteração recusada pelo teste de escalonabilidade: {msg}"
                aviso_forcado = f" ATENÇÃO: o teste de escalonabilidade (desligado) reprovaria: {msg}."
        tcb.duracao, tcb.prazo, tcb.periodo = duracao, prazo, periodo
        tcb.cor = cor
        if ingresso != tcb.ingresso:
            tcb.reajustar_ingresso(ingresso)
        if periodo != antigos[2] and tcb.estado not in ("NOVA", "REJEITADA", "TERMINADA"):
            # O novo período conta a partir da última ativação (instância/período corrente). Sem
            # isto a fase seria (relogio - ingresso) % novo_periodo, sem relação com a execução.
            tcb.inicio_periodos = tcb.instante_ativacao

        if tcb.eh_servidor():
            if tcb.tipo != "SERVIDOR_BS":
                tcb.capacidade_atual = min(tcb.capacidade_atual, tcb.duracao)
        elif tcb.estado in ESTADOS_INSTANCIA_ATIVA:
            # O novo prazo vale para a instância corrente (corrige limitação do Projeto A)
            tcb.deadline_absoluto = tcb.instante_ativacao + tcb.prazo
            if tcb.deadline_absoluto > self.relogio:
                tcb.deadline_perdido = False

        estado_antes = tcb.estado
        self._aplicar_estado(tcb, novo_estado)
        # A edição pode ter esvaziado a fila de um PS sem que ele executasse (p.ex. a tarefa que
        # ele atendia foi suspensa): a capacidade que sobrou é descartada já, não no próximo tick.
        self._descartar_capacidade_ociosa()
        self._atualizar_estado_servidores()
        self.registrar_log("AVISO" if aviso_forcado else "INFO",
                           f"Edição manual em '{tcb.id}': duração {antigos[0]}→{duracao}, "
                           f"prazo {self._fmt_prazo(antigos[1])}→{self._fmt_prazo(prazo)}, "
                           f"período {antigos[2]}→{periodo}, estado {estado_antes}→{tcb.estado}."
                           + aviso_forcado)
        self._substituir_snapshot_atual()
        return True, f"Tarefa {tcb.id} atualizada.{aviso_forcado}"

    @staticmethod
    def _fmt_prazo(valor):
        """Formata um prazo para mensagens: '∞' quando a tarefa não tem prazo."""
        return "∞" if valor == SEM_PRAZO else str(valor)

    def adicionar_tarefa(self, tcb):
        """
        Cria uma tarefa durante a simulação (ou num sistema criado vazio).
        Se ela entra AGORA (ingresso <= tick atual), o teste de escalonabilidade roda NA HORA e,
        se reprovar, a inserção é BARRADA: a tarefa não entra no sistema e o motivo volta para a
        interface e para o log (req. B.3; cenário 14 "o teste deve rodar na hora e barrar").
        Se o ingresso é futuro, ela fica NOVA e é testada no tick do ingresso, como as do arquivo;
        nesse caso a mensagem já traz uma previsão do resultado com o conjunto atual.
        """
        if self._buscar(tcb.id) is not None or any(str(t.id).upper() == tcb.id.upper() for t in self.tarefas):
            return False, f"Já existe uma tarefa com id '{tcb.id}'."
        nota = ""
        if tcb.ingresso < self.relogio:
            tcb.reajustar_ingresso(self.relogio)
            nota = f" O ingresso foi ajustado para o tick atual ({self.relogio})."
        tcb.estado = "NOVA"

        if tcb.ingresso == self.relogio:
            aceita, motivo, avisos, forcada = self._decidir_admissao(tcb)
            if not aceita:
                self.registrar_log("ERRO", f"Inserção manual de '{tcb.id}' BARRADA pelo teste de "
                                           f"escalonabilidade: {motivo}.")
                self._substituir_snapshot_atual()
                return False, (f"Inserção de '{tcb.id}' recusada pelo teste de escalonabilidade "
                               f"({self.nome_escalonador}, {len(self.processadores)} CPU(s)):\n{motivo}.")
            self.tarefas.append(tcb)
            self.registrar_log("INFO", f"Tarefa '{tcb.id}' criada manualmente no tick {self.relogio}.{nota}")
            self._registrar_aceite(tcb, motivo, avisos, forcada)
            self._substituir_snapshot_atual()
            extra = "".join(f"\nAtenção: {a}." for a in avisos)
            if forcada:
                return True, (f"Tarefa '{tcb.id}' aceita SEM GARANTIA (teste de escalonabilidade "
                              f"desligado).{nota}\nO teste reprovaria: {motivo}.{extra}")
            return True, f"Tarefa '{tcb.id}' aceita: {motivo}.{nota}{extra}"

        self.tarefas.append(tcb)
        # Previsão pela mesma simulação em cópia usada no aviso ao abrir o arquivo.
        recusa = next((m for tid, _, m in self.prever_admissao() if tid == str(tcb.id)), None)
        previsao = "seria ACEITA" if recusa is None else f"seria REJEITADA ({recusa})"
        self.registrar_log("INFO", f"Tarefa '{tcb.id}' criada manualmente; será submetida ao teste "
                                   f"de escalonabilidade no tick {tcb.ingresso}.{nota}")
        self._substituir_snapshot_atual()
        return True, (f"Tarefa '{tcb.id}' criada; será submetida ao teste de escalonabilidade "
                      f"no tick {tcb.ingresso}.{nota}\nPrevisão com o conjunto atual: {previsao}.")

    def _substituir_snapshot_atual(self):
        # Qualquer edição invalida o futuro já calculado: o histórico gravado a partir do estado
        # antigo deixaria de ser verdadeiro, então a linha do tempo é cortada aqui (ramificação).
        self.historico.invalidar_futuro_por_edicao()
        self.historico.substituir_atual(self._novo_snapshot())

    def trocar_escalonador(self, nome):
        """Troca o algoritmo durante a simulação (req. A.3.1). O quantum é mantido. O conjunto
        atual é testado de novo com o novo algoritmo, só para avisar."""
        classe = ESCALONADORES.get(str(nome).upper())
        if classe is None:
            return False, f"Algoritmo '{nome}' desconhecido."
        self.escalonador = classe()
        self.escalonador.quantum = self.quantum
        ok, msg = testar_carga(itens_de_carga(self._admitidas()), len(self.processadores), self.nome_escalonador)
        aviso = "" if ok else f" ATENÇÃO: o conjunto atual não passa no teste de escalonabilidade do {nome}: {msg}."
        # A troca não desfaz admissões já feitas (mudar de algoritmo não é "criar tarefa"), mas o
        # usuário é avisado, e o aviso também fica no log para não se perder.
        self.registrar_log("AVISO" if not ok else "INFO", f"Algoritmo alterado para {nome}.{aviso}")
        self._substituir_snapshot_atual()
        return True, f"Algoritmo alterado para {nome}.{aviso}"

    def definir_admissao(self, ativo):
        """
        Liga/desliga o teste de escalonabilidade (modo diagnóstico, cenário 15). Muda as decisões
        de admissão FUTURAS, então o futuro já calculado é descartado, como em qualquer edição.
        """
        ativo = bool(ativo)
        if ativo == self.admissao_ativa:
            return
        self.admissao_ativa = ativo
        self.registrar_log("INFO" if ativo else "AVISO",
                           "Teste de escalonabilidade " + ("REATIVADO." if ativo else
                           "DESLIGADO (modo diagnóstico): tarefas que seriam rejeitadas serão aceitas "
                           "sem garantia e podem perder prazos."))
        self._substituir_snapshot_atual()

    def alterar_num_cpus(self, novo):
        """
        Muda a quantidade de CPUs durante a simulação (req. A.3.1: configurar "antes e durante").
        * Aumentar: sempre permitido; novas CPUs recebem ids novos (não reaproveitam o id de uma
          CPU removida, para o Gantt não misturar a história das duas).
        * Reduzir: as CPUs de maior número saem; quem executava nelas volta à fila de prontos.
          Como menos CPUs podem quebrar a garantia dada na admissão, a redução é recusada se o
          conjunto aceito deixar de passar no teste de escalonabilidade (salvo no modo diagnóstico).
        As CPUs removidas ficam guardadas para o Gantt mostrar o que fizeram antes de sair.
        """
        try:
            novo = int(novo)
        except (TypeError, ValueError):
            return False, "A quantidade de CPUs deve ser um número inteiro."
        atual = len(self.processadores)
        if novo < 1:
            return False, "O sistema precisa de pelo menos 1 CPU (req. geral 2)."
        if novo == atual:
            return True, f"O sistema já tem {atual} CPU(s)."
        ok, msg = testar_carga(itens_de_carga(self._admitidas()), novo, self.nome_escalonador)
        if not ok and novo < atual and self.admissao_ativa:
            return False, (f"Redução para {novo} CPU(s) recusada: o conjunto já aceito deixaria de "
                           f"passar no teste de escalonabilidade ({msg}).")
        if novo > atual:
            prox = 1 + max(c.id for c in self.processadores + self.processadores_removidos)
            for k in range(novo - atual):
                self.processadores.append(Processador(prox + k))
        else:
            saem = self.processadores[novo:]
            self.processadores = self.processadores[:novo]
            for cpu in saem:
                tcb = cpu.desalocar_tarefa()
                if tcb is not None and not tcb.eh_servidor():
                    tcb.estado = "PRONTA"
                    if tcb not in self.fila_prontos:
                        self.fila_prontos.append(tcb)
                cpu.desligar()
                cpu.removida_em = self.relogio
                self.processadores_removidos.append(cpu)
        self._atualizar_estado_servidores()
        aviso = "" if ok else f" ATENÇÃO: o conjunto aceito não passa no teste com {novo} CPU(s): {msg}."
        self.registrar_log("AVISO" if aviso else "INFO", f"Quantidade de CPUs alterada de {atual} para {novo}.{aviso}")
        self._substituir_snapshot_atual()
        return True, f"Quantidade de CPUs alterada de {atual} para {novo}.{aviso}"
