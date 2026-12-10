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
        # Nova ação no meio do histórico: o futuro antigo deixa de valer. Guardar um snapshot
        # completo por tick (em vez de desfazer operações) torna retroceder trivial e à prova de
        # bugs de "desfazer": custa memória, mas as simulações do trabalho são pequenas.
        self.invalidar_futuro_por_edicao()
        self._historico.append(snapshot)
        self._indice_atual += 1

    def desfazer(self):
        """Volta um passo no histórico e devolve o snapshot desse tick, ou None se já está no
        início."""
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
        """Devolve o snapshot do passo atual, ou None se o histórico está vazio."""
        if 0 <= self._indice_atual < len(self._historico):
            return self._historico[self._indice_atual]
        return None

    def invalidar_futuro_por_edicao(self):
        """Descarta os passos à frente do atual. Depois de uma edição, o futuro antigo deixa de ser
        válido e precisa ser simulado de novo."""
        if self._indice_atual < len(self._historico) - 1:
            self._historico = self._historico[:self._indice_atual + 1]

    def substituir_atual(self, snapshot):
        """Substitui o snapshot do passo atual. Usado depois de uma edição feita no próprio tick,
        para o retroceder/avançar enxergar a edição."""
        self._historico[self._indice_atual] = snapshot
