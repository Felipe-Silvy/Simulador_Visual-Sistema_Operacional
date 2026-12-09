import copy


class SnapshotSimulacao:
    """
    Memento: cópia completa do estado do simulador num tick.
    Tudo é copiado numa única chamada de deepcopy para que as referências cruzadas
    (CPU -> tarefa, servidor -> tarefa servida, filas) continuem apontando para os
    mesmos objetos copiados.
    """

    def __init__(self, relogio, processadores, tarefas, fila_prontos,
                 fila_aperiodicas, nome_escalonador):
        self.relogio = relogio
        # O algoritmo ativo agora é guardado: retroceder restaura também o algoritmo
        self.nome_escalonador = nome_escalonador
        self.processadores, self.tarefas, self.fila_prontos, self.fila_aperiodicas = (
            copy.deepcopy((processadores, tarefas, fila_prontos, fila_aperiodicas))
        )

    def copiar_estado(self):
        # Devolve uma cópia, para que o snapshot guardado nunca seja alterado
        return copy.deepcopy(
            (self.processadores, self.tarefas, self.fila_prontos, self.fila_aperiodicas)
        )
