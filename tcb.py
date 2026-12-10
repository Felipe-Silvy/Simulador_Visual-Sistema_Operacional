import re
from gantt import EventoGantt

# IDs BSxx/PSxx/DSxx/SSxx identificam servidores (req. B.2), sem diferenciar maiúsculas
PADRAO_SERVIDOR = re.compile(r"^(BS|PS|DS|SS)\d+$", re.IGNORECASE)

# Prazo "infinito": usado por aperiódicas sem prazo informado
SEM_PRAZO = float("inf")

# Periódicas e servidores encerram após este número de ativações (req. A.4.4)
LIMITE_INSTANCIAS = 10

ESTADOS_TERMINAIS = ("TERMINADA", "REJEITADA")
ESTADOS_INSTANCIA_ATIVA = ("PRONTA", "EXECUTANDO", "SUSPENSA")   # há uma instância em andamento
ESTADOS_SERVIDOR_ATIVO = ("AGUARDANDO", "PRONTA", "EXECUTANDO")  # servidor apto a trabalhar


def chave_ordenacao_id(valor):
    """
    Ordenação "natural" de IDs: numéricos por valor (2 < 10) e textos em ordem
    alfabética, com números embutidos tratados como números (T2 < T10).
    Corrige o bug anterior, em que qualquer ID não numérico valia 0.
    """
    partes = re.split(r"(\d+)", str(valor).upper())
    return [(0, int(p)) if p.isdigit() else (1, p) for p in partes if p]


class TCB:
    """
    Bloco de Controle de Tarefa (Task Control Block).
    Guarda, numa única estrutura, tudo sobre uma tarefa periódica, aperiódica,
    esporádica ou servidor: parâmetros de entrada, estado e histórico de eventos (req. A.1.3).

    Servidores usam os mesmos campos das demais tarefas (duracao = capacidade, periodo =
    período de reposição) em vez de uma classe à parte: o formato do arquivo é o mesmo (req. B.2.1)
    e o escalonador RM/EDF trata servidor e periódica pela mesma chave de prioridade.
    O histórico de eventos mora aqui porque o Gantt é desenhado SÓ a partir dele: nada é
    "adivinhado" pela interface, então tela e SVG exportado não podem divergir.
    """

    def __init__(self, id, cor, ingresso, duracao, periodo, prazo, eventos):
        # ---- Parâmetros do arquivo de configuração ----
        self.id = str(id)               # String: aceita "1", "T1", "BS01"...
        self.cor = cor
        self.ingresso = ingresso
        self.duracao = duracao          # Nos servidores é a CAPACIDADE
        self.periodo = periodo          # 0 = aperiódica, <0 = esporádica (|periodo| = intervalo mínimo)
        self.prazo = SEM_PRAZO if prazo is None else prazo
        self.eventos = eventos

        # ---- Classificação ----
        self.tipo = self._identificar_tipo()
        self.instantes_esporadicos = self._parsear_eventos_esporadicos()

        # ---- Estado dinâmico ----
        # O teste de escalonabilidade NÃO roda ao carregar o arquivo: toda tarefa nasce NOVA e
        # só é avaliada no instante do seu ingresso (req. B.3, tarefas criadas durante a execução).
        # NOVA -> (teste de escalonabilidade) -> AGUARDANDO | REJEITADA
        # AGUARDANDO -> PRONTA -> EXECUTANDO -> AGUARDANDO/TERMINADA ; SUSPENSA (manual)
        self.estado = "NOVA"
        self.tempo_executado = 0          # Ticks executados na instância atual
        self.instante_ativacao = 0        # Quando a instância atual chegou
        self.deadline_absoluto = 0        # Limite da instância atual
        self.deadline_perdido = False     # Já registrou DEADLINE_MISS nesta instância?
        self.execucoes_concluidas = 0
        self.ocorrencias_abortadas = 0    # Esporádicas canceladas manualmente
        self.chegadas_pendentes = []      # Esporádica: chegadas que aguardam a instância anterior terminar
        self.cpu_atual = None             # CPU onde está executando agora (None se nenhuma)
        self.motivo_rejeicao = ""
        self.historico_eventos = []       # Linha do tempo para o Gantt
        # Referência da série de ativações periódicas: ativa em inicio_periodos + k*periodo.
        # Nasce igual ao ingresso; só muda quando o usuário altera o PERÍODO durante a simulação
        # (o novo período passa a contar a partir da última ativação, sem "pular" para uma fase
        # que não tem relação com o que já executou). Campo separado de `ingresso` para não
        # perder o instante de criação informado no arquivo.
        self.inicio_periodos = ingresso
        # Aperiódica escolhida por SORTEIO na fila (critério 5 do req. A.4.3): o marcador só é
        # desenhado quando ela (re)começa a executar, não quando é retirada da fila.
        self.sorteio_pendente = False
        # Aperiódica/esporádica aceita COM garantia de prazo por um servidor PS/DS/SS (e não "sem
        # garantia", via BS ou com o teste desligado). Admissões futuras não podem quebrar a
        # garantia das esporádicas marcadas aqui (ver admissao._protege_esporadicas).
        self.garantida = False

        # ---- Estado exclusivo dos servidores ----
        self.capacidade_atual = 0         # Capacidade restante
        self.tarefa_servida = None        # Aperiódica/esporádica retirada da fila e em atendimento
        self.reposicoes = []              # Sporadic Server: lista de (instante, quantidade)
        self.inicio_ocupacao = None       # Sporadic Server: início do intervalo de consumo
        self.consumo_ocupacao = 0         # Sporadic Server: consumo desse intervalo
        self.apto_desde = None            # Servidor: instante em que ficou apto a executar (base do prazo do SS)
        self.ativacoes_periodicas = 0     # Períodos já iniciados (critério de parada)

    # ---------- Classificação ----------
    def _identificar_tipo(self):
        if PADRAO_SERVIDOR.match(self.id):
            return f"SERVIDOR_{self.id[:2].upper()}"
        if self.periodo == 0:
            return "APERIODICA"
        if self.periodo < 0:
            return "ESPORADICA"
        return "PERIODICA"

    def eh_servidor(self):
        """Verdadeiro para BS/PS/DS/SS (tipo identificado pelo prefixo do ID, req. B.2)."""
        return self.tipo.startswith("SERVIDOR_")

    def eh_aperiodica_ou_esporadica(self):
        """Verdadeiro para tarefas que só podem rodar por meio de servidores (req. B.1.1)."""
        return self.tipo in ("APERIODICA", "ESPORADICA")

    def instancia_ativa(self):
        """Verdadeiro se a tarefa tem uma instância em andamento (pronta, executando ou suspensa)."""
        return self.estado in ESTADOS_INSTANCIA_ATIVA

    def atingiu_limite_execucoes(self):
        """
        True se esta periódica já concluiu LIMITE_INSTANCIAS execuções (req. A.4.4).
        Existe como método (e não só dentro de concluir_execucao) para que o simulador possa
        perguntar ANTES de reativar a tarefa: assim o limite vale mesmo que o estado tenha sido
        alterado por outro caminho (edição manual, retrocesso/avanço do histórico).
        """
        return self.tipo == "PERIODICA" and self.execucoes_concluidas >= LIMITE_INSTANCIAS

    def _parsear_eventos_esporadicos(self):
        # Converte os instantes relativos da lista_eventos em ticks absolutos (ingresso + instante),
        # como pede o req. B.1.3 ("tempo relativo ao instante de criação da tarefa"). A ordem e o
        # intervalo mínimo já foram validados pelo leitor; o sorted() aqui só protege tarefas
        # criadas por outros caminhos.
        if self.periodo >= 0 or not self.eventos:
            return []
        instantes = []
        for item in self.eventos:
            for pedaco in item.split(","):
                if pedaco.strip().isdigit():
                    instantes.append(self.ingresso + int(pedaco.strip()))
        return sorted(instantes)

    def reajustar_ingresso(self, novo_ingresso):
        # Usado ao criar tarefas durante a simulação (ou editar o ingresso de uma tarefa que
        # ainda não entrou): recalcula os instantes absolutos e a base das ativações periódicas
        self.ingresso = novo_ingresso
        self.inicio_periodos = novo_ingresso
        self.instantes_esporadicos = self._parsear_eventos_esporadicos()

    # ---------- Ciclo de vida ----------
    def ativar_tarefa(self, tempo):
        # Prepara uma nova instância; "tempo" é o instante de chegada (base do prazo)
        self.estado = "PRONTA"
        self.tempo_executado = 0
        self.instante_ativacao = tempo
        self.deadline_absoluto = tempo + self.prazo
        self.deadline_perdido = False

    def adicionar_evento(self, tipo, tempo_inicio, tempo_fim, cpu_id=None,
                         houve_sorteio=False, detalhe=None):
        """Registra um evento no histórico do TCB. Tudo o que o Gantt desenha vem daqui, e o TCB
        guarda a vida inteira da tarefa (req. A.1.3)."""
        self.historico_eventos.append(
            EventoGantt(tipo, tempo_inicio, tempo_fim, cpu_id, houve_sorteio, detalhe)
        )

    def concluir_execucao(self):
        # Chamado quando a instância atinge a duração. Concluir é diferente de ser ativada: o
        # contador do limite de 10 (req. A.4.4) conta instâncias CONCLUÍDAS, então ativações
        # ignoradas por atraso não adiantam o fim da simulação.
        self.execucoes_concluidas += 1
        self.cpu_atual = None
        if self.tipo == "APERIODICA":
            self.estado = "TERMINADA"          # Executa uma única vez
        elif self.tipo == "ESPORADICA":
            self._avaliar_fim_esporadica()
        else:
            # Periódicas: encerram após LIMITE_INSTANCIAS instâncias concluídas
            self.estado = "TERMINADA" if self.execucoes_concluidas >= LIMITE_INSTANCIAS else "AGUARDANDO"

    def abortar_ocorrencia(self):
        # Esporádica cancelada manualmente: conta como ocorrência resolvida
        self.ocorrencias_abortadas += 1
        self.cpu_atual = None
        self._avaliar_fim_esporadica()

    def _avaliar_fim_esporadica(self):
        # Termina quando todas as ocorrências listadas foram concluídas ou abortadas
        resolvidas = self.execucoes_concluidas + self.ocorrencias_abortadas
        self.estado = "TERMINADA" if resolvidas >= len(self.instantes_esporadicos) else "AGUARDANDO"
