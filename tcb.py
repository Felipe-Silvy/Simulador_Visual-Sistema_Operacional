import re
from gantt import EventoGantt


class TCB:
    """
    Bloco de Controlo de Tarefa (Task Control Block).
    Armazena todas as informações estáticas e o estado atual de execução de cada tarefa ou servidor.
    """
    def __init__(self, id, cor, ingresso, duracao, periodo, prazo, eventos):
        # Configurações básicas informadas no arquivo de entrada
        self.id = str(id)  # Padronizado como string para suportar IDs numéricos e servidores (ex: BS01)
        self.cor = cor
        self.ingresso = ingresso
        self.duracao = duracao
        self.periodo = periodo
        self.prazo = prazo
        self.eventos = eventos

        # Classificação da entidade para o Projeto B
        self.tipo = self._identificar_tipo()
        self.capacidade_atual = duracao if self.eh_servidor() else 0
        self.instantes_esporadicos = self._parsear_eventos_esporadicos()

        # Variáveis que mudam dinamicamente durante a simulação
        self.estado = "AGUARDANDO"    # AGUARDANDO, PRONTA, EXECUTANDO ou TERMINADA
        self.tempo_executado = 0      # Quantos ticks a tarefa já rodou na instância atual
        self.deadline_absoluto = 0    # Instante limite exato para concluir esta instância
        self.execucoes_concluidas = 0 # Quantas vezes a tarefa já terminou com sucesso
        self.historico_eventos = []   # Linha do tempo de eventos para desenhar no gráfico de Gantt

    def _identificar_tipo(self):
        if re.match(r"^(BS|PS|DS|SS)\d+$", self.id.upper()):
            return f"SERVIDOR_{self.id[:2].upper()}"
        if self.periodo == 0:
            return "APERIODICA"
        if self.periodo < 0:
            return "ESPORADICA"
        return "PERIODICA"

    def eh_servidor(self):
        return self.tipo.startswith("SERVIDOR_")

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

    def ativar_tarefa(self, tempo):
        # Prepara a tarefa para uma nova rodada
        self.estado = "PRONTA"
        self.tempo_executado = 0
        self.deadline_absoluto = tempo + self.prazo
        if self.eh_servidor():
            self.capacidade_atual = self.duracao

    def adicionar_evento(self, tipo, tempo_inicio, tempo_fim, cpu_id=None, houve_sorteio=False):
        # Regista um novo acontecimento relevante no histórico da tarefa
        self.historico_eventos.append(EventoGantt(tipo, tempo_inicio, tempo_fim, cpu_id, houve_sorteio))

    def concluir_execucao(self):
        # Chamado quando a tarefa atinge o tempo necessário de execução
        self.execucoes_concluidas += 1

        if self.tipo == "APERIODICA":
            # Tarefa aperiódica executa apenas uma vez
            self.estado = "TERMINADA"
        elif self.tipo == "ESPORADICA":
            # Termina definitivamente após concluir todas as ocorrências listadas nos eventos
            if self.execucoes_concluidas >= len(self.instantes_esporadicos):
                self.estado = "TERMINADA"
            else:
                self.estado = "AGUARDANDO"
        else:
            # Tarefas periódicas e servidores encerram após 10 instâncias (critério de parada)
            if self.execucoes_concluidas >= 10:
                self.estado = "TERMINADA"
            else:
                self.estado = "AGUARDANDO"