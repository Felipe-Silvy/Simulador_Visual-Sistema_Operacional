import copy


class SnapshotSimulacao:
    """
    Memento: cópia completa do estado do simulador num tick.

    Tudo é copiado numa única chamada de deepcopy para que as referências cruzadas
    (CPU -> tarefa, servidor -> tarefa servida, filas) continuem apontando para os
    mesmos objetos copiados. Copiar cada coisa separadamente criaria duas versões
    diferentes do mesmo TCB e o estado restaurado ficaria incoerente.

    O LOG da simulação também entra no snapshot. Motivo: ao retroceder, o painel de log
    precisa mostrar só o que já tinha acontecido até aquele tick (inclusive as rejeições do
    teste de escalonabilidade); se o log ficasse fora do histórico, mostraria "o futuro".
    """

    def __init__(self, relogio, processadores, tarefas, fila_prontos,
                 fila_aperiodicas, nome_escalonador, log=(), processadores_removidos=()):
        """Copia profundamente CPUs, tarefas e filas de uma vez só, para as referências cruzadas
        (CPU→TCB, fila→TCB, servidor→tarefa atendida) continuarem apontando para os mesmos
        objetos na cópia."""
        self.relogio = relogio
        # O algoritmo ativo agora é guardado: retroceder restaura também o algoritmo
        self.nome_escalonador = nome_escalonador
        self.processadores, self.tarefas, self.fila_prontos, self.fila_aperiodicas = (
            copy.deepcopy((processadores, tarefas, fila_prontos, fila_aperiodicas))
        )
        self.log = list(log)          # entradas são tuplas imutáveis: cópia rasa basta
        # CPUs retiradas pelo usuário (alterar_num_cpus). Não referenciam tarefas (são desalocadas
        # ao sair), por isso podem ser copiadas à parte sem quebrar referências cruzadas.
        self.processadores_removidos = copy.deepcopy(list(processadores_removidos))

    def copiar_removidos(self):
        """Devolve uma cópia das CPUs removidas, para restaurar sem alterar o snapshot guardado."""
        return copy.deepcopy(self.processadores_removidos)

    def copiar_estado(self):
        # Devolve uma cópia, para que o snapshot guardado nunca seja alterado
        return copy.deepcopy(
            (self.processadores, self.tarefas, self.fila_prontos, self.fila_aperiodicas)
        )
