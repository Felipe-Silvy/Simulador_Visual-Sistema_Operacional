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
    esporádica ou servidor: parâmetros de entrada, estado e histórico de eventos.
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

        # ---- Estado exclusivo dos servidores ----
        self.capacidade_atual = 0         # Capacidade restante
        self.tarefa_servida = None        # Aperiódica/esporádica retirada da fila e em atendimento
        self.reposicoes = []              # Sporadic Server: lista de (instante, quantidade)
        self.inicio_ocupacao = None       # Sporadic Server: início do intervalo de consumo
        self.consumo_ocupacao = 0         # Sporadic Server: consumo desse intervalo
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
        return self.tipo.startswith("SERVIDOR_")

    def eh_aperiodica_ou_esporadica(self):
        return self.tipo in ("APERIODICA", "ESPORADICA")

    def instancia_ativa(self):
        return self.estado in ESTADOS_INSTANCIA_ATIVA

    def _parsear_eventos_esporadicos(self):
        # Converte os instantes relativos da lista_eventos em ticks absolutos (ingresso + instante)
        if self.periodo >= 0 or not self.eventos:
            return []
        instantes = []
        for item in self.eventos:
            for pedaco in item.split(","):
                if pedaco.strip().isdigit():
                    instantes.append(self.ingresso + int(pedaco.strip()))
        return sorted(instantes)

    def reajustar_ingresso(self, novo_ingresso):
        # Usado ao criar tarefas durante a simulação: recalcula os instantes absolutos
        self.ingresso = novo_ingresso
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
        self.historico_eventos.append(
            EventoGantt(tipo, tempo_inicio, tempo_fim, cpu_id, houve_sorteio, detalhe)
        )

    def concluir_execucao(self):
        # Chamado quando a instância atinge a duração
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
