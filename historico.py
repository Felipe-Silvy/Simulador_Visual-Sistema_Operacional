class HistoricoSimulacao:
    """
    Linha do tempo de snapshots (Caretaker do padrão Memento).
    Permite voltar e avançar sem recalcular, e descarta o "futuro" quando o usuário
    edita o passado (ramificação da linha do tempo).
    """

    def __init__(self):
        self._historico = []      # Snapshots em ordem
        self._indice_atual = -1   # Posição atual

    def salvar(self, snapshot):
        # Nova ação no meio do histórico: o futuro antigo deixa de valer
        self.invalidar_futuro_por_edicao()
        self._historico.append(snapshot)
        self._indice_atual += 1

    def desfazer(self):
        if self._indice_atual > 0:
            self._indice_atual -= 1
            return self._historico[self._indice_atual]
        return None

    def refazer(self):
        # Reaproveita um futuro já calculado (resultado idêntico, inclusive sorteios)
        if self._indice_atual < len(self._historico) - 1:
            self._indice_atual += 1
            return self._historico[self._indice_atual]
        return None

    def obter_atual(self):
        if 0 <= self._indice_atual < len(self._historico):
            return self._historico[self._indice_atual]
        return None

    def invalidar_futuro_por_edicao(self):
        if self._indice_atual < len(self._historico) - 1:
            self._historico = self._historico[:self._indice_atual + 1]

    def substituir_atual(self, snapshot):
        self._historico[self._indice_atual] = snapshot
