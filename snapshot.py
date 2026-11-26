import copy


class SnapshotSimulacao:
    """
    Guarda uma cópia completa do estado do simulador num determinado tick.
    """
    def __init__(self, relogio, processadores, tarefas, fila_prontos, fila_aperiodicas=None):
        self.relogio = relogio
        self.fila_aperiodicas = fila_aperiodicas if fila_aperiodicas is not None else []
        self.processadores, self.tarefas, self.fila_prontos, self.fila_aperiodicas = copy.deepcopy(
            (processadores, tarefas, fila_prontos, self.fila_aperiodicas)
        )

    def copiar_estado(self):
        return copy.deepcopy(
            (self.processadores, self.tarefas, self.fila_prontos, self.fila_aperiodicas)
        )