"""
Políticas dos servidores de tarefas aperiódicas/esporádicas (Projeto B).

Servidores PS, DS e SS são tarefas periódicas de capacidade Cs (campo duracao) e
período Ts (campo periodo), escalonadas por RM/EDF como qualquer outra. O BS
(Background) não tem prioridade: só usa CPUs que ficariam ociosas.

As classes abaixo não guardam estado: todo o estado fica no TCB do servidor
(para que os snapshots do histórico o restaurem corretamente).
"""


class ServidorBase:
    sigla = "BASE"
    segundo_plano = False    # True: não participa do escalonamento RM/EDF

    def ao_admitir(self, srv, tempo):
        srv.capacidade_atual = srv.duracao
        srv.deadline_absoluto = tempo + srv.prazo

    def ao_inicio_periodo(self, srv, tempo, fila):
        """Início de cada período. Devolve True se a capacidade foi reposta."""
        srv.deadline_absoluto = tempo + srv.prazo
        return False

    def repor(self, srv, tempo):
        """Reposições programadas (só o SS usa). Devolve True se repôs algo."""
        return False

    def pode_servir(self, srv):
        return srv.capacidade_atual > 0

    def elegivel(self, srv):
        # Só disputa CPU quem tem capacidade E uma tarefa retirada da fila
        return srv.tarefa_servida is not None and self.pode_servir(srv)

    def consumir(self, srv, tempo):
        """Consome 1 tick de capacidade."""
        srv.capacidade_atual -= 1
        if srv.capacidade_atual <= 0:
            srv.adicionar_evento("ESGOTADA", tempo + 1, tempo + 1)

    def apos_tick(self, srv, fila, tempo):
        """Gancho chamado depois de cada tick em que o servidor executou."""


class ServidorBS(ServidorBase):
    """Background Server: atende aperiódicas só quando sobra CPU; sem capacidade."""
    sigla = "BS"
    segundo_plano = True

    def ao_admitir(self, srv, tempo):
        srv.capacidade_atual = 0

    def pode_servir(self, srv):
        return True

    def consumir(self, srv, tempo):
        pass  # não gasta capacidade


class ServidorPS(ServidorBase):
    """
    Polling Server: no início do período, se há trabalho, recebe Cs; se a fila está
    vazia, perde a capacidade até o próximo período. Quando esvazia a fila, descarta o resto.
    """
    sigla = "PS"

    def ao_admitir(self, srv, tempo):
        srv.capacidade_atual = 0
        srv.deadline_absoluto = tempo + srv.prazo

    def ao_inicio_periodo(self, srv, tempo, fila):
        srv.deadline_absoluto = tempo + srv.prazo
        antes = srv.capacidade_atual
        tem_trabalho = srv.tarefa_servida is not None or bool(fila)
        srv.capacidade_atual = srv.duracao if tem_trabalho else 0
        return srv.capacidade_atual > antes

    def apos_tick(self, srv, fila, tempo):
        if srv.tarefa_servida is None and not fila and srv.capacidade_atual > 0:
            srv.capacidade_atual = 0
            srv.adicionar_evento("ESGOTADA", tempo, tempo)


class ServidorDS(ServidorBase):
    """Deferrable Server: guarda a capacidade durante o período; repõe Cs a cada período."""
    sigla = "DS"

    def ao_inicio_periodo(self, srv, tempo, fila):
        srv.deadline_absoluto = tempo + srv.prazo
        antes = srv.capacidade_atual
        srv.capacidade_atual = srv.duracao
        return srv.capacidade_atual > antes


class ServidorSS(ServidorBase):
    """
    Sporadic Server: o que foi consumido num intervalo de atividade é reposto Ts ticks
    depois do início desse intervalo (regra simplificada de reposição).
    """
    sigla = "SS"

    def consumir(self, srv, tempo):
        if srv.inicio_ocupacao is None:           # começou um novo intervalo de atividade
            srv.inicio_ocupacao = tempo
            srv.deadline_absoluto = tempo + srv.prazo
        srv.consumo_ocupacao += 1
        super().consumir(srv, tempo)

    def apos_tick(self, srv, fila, tempo):
        # O intervalo termina quando acaba a capacidade ou o trabalho
        if srv.capacidade_atual <= 0 or (srv.tarefa_servida is None and not fila):
            if srv.consumo_ocupacao > 0:
                srv.reposicoes.append((srv.inicio_ocupacao + srv.periodo, srv.consumo_ocupacao))
            srv.inicio_ocupacao = None
            srv.consumo_ocupacao = 0

    def repor(self, srv, tempo):
        devidas = [r for r in srv.reposicoes if r[0] <= tempo]
        if not devidas:
            return False
        srv.reposicoes = [r for r in srv.reposicoes if r[0] > tempo]
        antes = srv.capacidade_atual
        srv.capacidade_atual = min(srv.duracao, antes + sum(q for _, q in devidas))
        return srv.capacidade_atual > antes


_POLITICAS = {
    "SERVIDOR_BS": ServidorBS(),
    "SERVIDOR_PS": ServidorPS(),
    "SERVIDOR_DS": ServidorDS(),
    "SERVIDOR_SS": ServidorSS(),
}


def obter_servidor(tcb):
    """Política (sem estado) correspondente ao tipo do servidor."""
    return _POLITICAS[tcb.tipo]
