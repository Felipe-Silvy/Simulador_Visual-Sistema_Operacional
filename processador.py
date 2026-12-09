class Processador:
    """Representa uma unidade de processamento (CPU) do sistema."""

    def __init__(self, id):
        self.id = id
        self.estado = "DESLIGADO"             # "ATIVO" ou "DESLIGADO"
        self.tarefa_atual = None              # Tarefa (ou servidor) rodando nesta CPU
        self.tempo_desligado_acumulado = 0    # Total de ticks desligada (req. 1.2)
        self.ticks_desligada = []             # Cada tick em que ficou desligada (para o Gantt)

    def alocar_tarefa(self, tcb):
        # Atribui a tarefa à CPU e marca ambos como ativos
        self.tarefa_atual = tcb
        self.estado = "ATIVO"
        tcb.estado = "EXECUTANDO"
        tcb.cpu_atual = self.id

    def desalocar_tarefa(self):
        # Remove a tarefa da CPU; o destino dela é decidido pelo simulador
        tcb = self.tarefa_atual
        self.tarefa_atual = None
        if tcb is not None:
            tcb.cpu_atual = None
        return tcb

    def desligar(self):
        # Sem trabalho para esta CPU: ela é desligada
        if self.tarefa_atual is not None:
            self.tarefa_atual.cpu_atual = None
        self.tarefa_atual = None
        self.estado = "DESLIGADO"

    def registrar_tick_desligado(self, tick):
        self.ticks_desligada.append(tick)
