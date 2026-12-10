"""
Políticas dos servidores de tarefas aperiódicas/esporádicas (Projeto B, req. B.2).

Modelo adotado
--------------
PS, DS e SS são tarefas periódicas de capacidade Cs (campo `duracao`) e período Ts (campo
`periodo`), escalonadas por RM/EDF como qualquer outra. O BS (Background) não tem prioridade:
só usa CPUs que ficariam ociosas.

Por que as classes NÃO guardam estado
-------------------------------------
Todo o estado de um servidor (capacidade, intervalo de consumo, reposições agendadas...) mora no
TCB dele. A razão é o histórico: o SnapshotSimulacao faz deepcopy dos TCBs, então ao retroceder/
avançar a simulação o estado do servidor volta junto. Se a política guardasse estado próprio
(atributos da instância em `_POLITICAS`), retroceder deixaria a política "no futuro" e o servidor
se comportaria de forma incoerente. Por isso as políticas são objetos únicos e sem atributos.

Ganchos que o simulador chama (todos opcionais; o padrão é não fazer nada)
-------------------------------------------------------------------------
ao_admitir           quando o teste de escalonabilidade aceita o servidor
ao_inicio_periodo    a cada início de período (reposição de capacidade do PS/DS)
repor                a cada tick (reposições agendadas do SS)
ao_ficar_apto        no tick em que o servidor passa a ter trabalho E capacidade (abre o
                     intervalo ativo do SS)
ao_deixar_apto       no tick em que deixa de ter trabalho ou capacidade (fecha o intervalo do SS)
consumir             a cada tick em que o servidor executa
apos_tick            logo depois de um tick em que o servidor executou
descartar_se_ociosa  a cada tick e após edições manuais (regra de descarte do PS)
"""


class ServidorBase:
    sigla = "BASE"
    segundo_plano = False    # True: não participa do escalonamento RM/EDF

    # Prazo PRÓPRIO do servidor (req. B / cenário 15: "tarefa ou servidor perde o prazo").
    # PS e SS prometem entregar a capacidade até o prazo; se no prazo ainda sobra capacidade E há
    # tarefa para atender, o servidor não conseguiu executar a tempo: é perda de prazo do servidor.
    # O DS não entra: adiar a capacidade para o fim do período é a própria definição dele, então
    # "sobrar capacidade no prazo" não indica falha. O BS não tem prazo (segundo plano).
    verifica_prazo_proprio = False

    def novo_prazo(self, srv, tempo):
        """Define um novo prazo absoluto e rearma a detecção de perda de prazo do servidor."""
        srv.deadline_absoluto = tempo + srv.prazo
        srv.deadline_perdido = False

    def perdeu_prazo(self, srv, tempo, fila=()):
        """True se, no instante `tempo`, o servidor ainda deve capacidade ao trabalho pendente."""
        tem_trabalho = srv.tarefa_servida is not None or bool(fila)
        return (self.verifica_prazo_proprio and not srv.deadline_perdido
                and tempo >= srv.deadline_absoluto
                and srv.capacidade_atual > 0 and tem_trabalho)

    def ao_admitir(self, srv, tempo):
        """Ao ser admitido, o servidor começa com a capacidade cheia e recebe o prazo do primeiro
        período."""
        srv.capacidade_atual = srv.duracao
        self.novo_prazo(srv, tempo)

    def ao_inicio_periodo(self, srv, tempo, fila):
        """Início de cada período. Devolve True se a capacidade foi reposta."""
        self.novo_prazo(srv, tempo)
        return False

    def repor(self, srv, tempo):
        """Reposições programadas (só o SS usa). Devolve True se repôs algo."""
        return False

    def ao_ficar_apto(self, srv, tempo):
        """O servidor acabou de ficar apto (tem tarefa para atender e capacidade)."""

    def ao_deixar_apto(self, srv, tempo):
        """O servidor deixou de estar apto (ficou sem tarefa, sem capacidade ou foi suspenso)."""

    def pode_servir(self, srv):
        """Um servidor com capacidade pode atender a fila. Subclasses refinam (o BS não tem
        capacidade)."""
        return srv.capacidade_atual > 0

    def elegivel(self, srv):
        # Só disputa CPU quem tem capacidade E uma tarefa já retirada da fila: um servidor sem
        # nada para atender ocuparia uma CPU à toa e tiraria a vez de tarefas periódicas.
        return srv.tarefa_servida is not None and self.pode_servir(srv)

    def consumir(self, srv, tempo):
        """Consome 1 tick de capacidade."""
        srv.capacidade_atual -= 1
        if srv.capacidade_atual <= 0:
            srv.adicionar_evento("ESGOTADA", tempo + 1, tempo + 1)

    def apos_tick(self, srv, fila, tempo):
        """Gancho chamado depois de cada tick em que o servidor executou."""

    def descartar_se_ociosa(self, srv, fila, tempo):
        """Descarta capacidade sem uso, se a política mandar. Devolve True se descartou."""
        return False


class ServidorBS(ServidorBase):
    """Background Server: atende aperiódicas só quando sobra CPU; sem capacidade."""
    sigla = "BS"
    segundo_plano = True

    def ao_admitir(self, srv, tempo):
        """O BS não tem capacidade nem garantia: roda só no tempo ocioso das CPUs."""
        srv.capacidade_atual = 0

    def pode_servir(self, srv):
        """O BS sempre pode servir, mas só ocupa CPUs livres (ver Simulador._alocar_background)."""
        return True

    def consumir(self, srv, tempo):
        pass  # não gasta capacidade: ele só usa o que nenhuma outra tarefa quis


class ServidorPS(ServidorBase):
    """
    Polling Server.

    Regra (cap. "Escalonamento de Tempo-Real"): no início de cada período, se há trabalho
    aperiódico, o servidor recebe Cs; se não há, fica sem capacidade até o próximo período. Além
    disso, se a fila esvazia ANTES de a capacidade acabar, o que sobrou é DESCARTADO NA HORA
    (diferença essencial para o DS, que guardaria a capacidade até o fim do período).

    Invariante que a classe garante: "PS com capacidade > 0 => tem tarefa em atendimento OU há
    tarefa na fila". Ela é verificada de duas formas complementares:
      * `apos_tick`: logo depois de um tick em que o PS executou (caminho normal; o evento
        DESCARTE cai exatamente no instante em que a fila esvaziou);
      * `descartar_se_ociosa`, chamada pelo simulador a cada tick e depois de edições manuais:
        cobre os caminhos em que a fila esvazia SEM o PS ter executado (ex.: o usuário suspende
        ou termina a tarefa que ele atendia). Sem isso, a capacidade ficaria retida até o
        próximo período, exatamente o comportamento do DS que esta regra proíbe.
    """
    sigla = "PS"
    verifica_prazo_proprio = True

    def ao_admitir(self, srv, tempo):
        srv.capacidade_atual = 0        # PS só ganha capacidade se houver trabalho no início do período
        self.novo_prazo(srv, tempo)

    def ao_inicio_periodo(self, srv, tempo, fila):
        """PS no início do período: só ganha capacidade se houver trabalho pendente. Sem trabalho,
        a capacidade é perdida (cenário 8). Retorna True se a capacidade subiu, para o Gantt
        marcar a reposição."""
        self.novo_prazo(srv, tempo)
        antes = srv.capacidade_atual
        tem_trabalho = srv.tarefa_servida is not None or bool(fila)
        srv.capacidade_atual = srv.duracao if tem_trabalho else 0
        return srv.capacidade_atual > antes

    def descartar_se_ociosa(self, srv, fila, tempo):
        """PS descarta a capacidade restante assim que fica sem trabalho no meio do período: é o
        que diferencia o PS do DS. Marca DESCARTE no Gantt."""
        if srv.capacidade_atual > 0 and srv.tarefa_servida is None and not fila:
            srv.capacidade_atual = 0
            srv.adicionar_evento("DESCARTE", tempo, tempo)
            return True
        return False

    def apos_tick(self, srv, fila, tempo):
        """Depois de cada tick, o PS confere se ficou ocioso para descartar o que sobrou."""
        self.descartar_se_ociosa(srv, fila, tempo)


class ServidorDS(ServidorBase):
    """Deferrable Server: guarda a capacidade durante o período; repõe Cs a cada período."""
    sigla = "DS"

    def ao_inicio_periodo(self, srv, tempo, fila):
        """DS no início do período: repõe a capacidade inteira mesmo sem trabalho, e a guarda para
        atender uma aperiódica que chegue depois (cenário 9)."""
        self.novo_prazo(srv, tempo)
        antes = srv.capacidade_atual
        srv.capacidade_atual = srv.duracao      # repõe por inteiro, mesmo sem trabalho (é a "vantagem" do DS)
        return srv.capacidade_atual > antes


class ServidorSS(ServidorBase):
    """
    Sporadic Server.

    Em vez de repor tudo no início do período (como o DS), o SS repõe exatamente o que consumiu,
    mas só Ts ticks DEPOIS do instante em que começou a consumir. Isso faz o servidor interferir
    nas demais tarefas no máximo como uma tarefa periódica comum (Cs, Ts) e é o que torna a
    análise de escalonabilidade do SS igual à de uma periódica.

    "Intervalo ativo" (cap. 2, seção 2.8.1, figura 2.17):
      * ABRE quando o servidor fica APTO: tem pedido pendente (tarefa capturada) E capacidade
        (`inicio_ocupacao` = esse instante, gancho ao_ficar_apto);
      * CONTINUA ABERTO se o SS for preemptado por tarefa de prioridade MAIOR: no livro, a
        preempção de C pela tarefa A em t=5 "não define dois intervalos ativos", porque a
        prioridade em execução continua maior ou igual à do servidor;
      * FECHA quando o servidor deixa de estar apto: acabou o trabalho, zerou a capacidade ou
        foi suspenso (ganchos apos_tick e ao_deixar_apto);
      * ao fechar, agenda-se (inicio_ocupacao + Ts, capacidade consumida no intervalo).
    Com isso a figura 2.17 é reproduzida: o consumo de C (antes e depois da preempção por A) é
    reposto de uma vez em t = 4,5 + 10 = 14,5. É também a regra "início com pedido pendente e
    capacidade, fim sem pedido ou sem capacidade" discutida no fórum da disciplina.

    Por que continua seguro para o teste de escalonabilidade: toda capacidade consumida no
    intervalo é reposta Ts depois do INÍCIO do intervalo, nunca antes do próprio consumo + Ts
    menos o tempo já decorrido; assim, em qualquer janela de Ts ticks o SS consome no máximo
    Cs, e ele continua podendo ser tratado como uma periódica (Cs, Ts) (resultado de [SSL89]
    citado no capítulo: "a servidora SS pode ser substituída no teste do RM por uma tarefa
    periódica com período PSS e tempo de computação CSS").
    """
    sigla = "SS"
    verifica_prazo_proprio = True

    def ao_ficar_apto(self, srv, tempo):
        # Abre o intervalo ativo (ver docstring da classe) e rearma a detecção de perda do prazo
        # próprio, que é contada a partir deste instante (perdeu_prazo).
        # O prazo usado como chave do EDF NÃO é mexido aqui: o professor orientou que "o servidor
        # é uma tarefa periódica e deve ser tratada como tal", então ele vale início do período
        # + prazo, renovado em ao_inicio_periodo, igual ao PS e ao DS.
        if srv.inicio_ocupacao is None:
            srv.inicio_ocupacao = tempo
        srv.deadline_perdido = False

    def ao_deixar_apto(self, srv, tempo):
        # Sem trabalho, sem capacidade ou suspenso: o intervalo ativo termina.
        if srv.inicio_ocupacao is not None:
            self._fechar_intervalo(srv)

    def ao_inicio_periodo(self, srv, tempo, fila):
        # Prazo de tarefa periódica (chave do EDF), sem rearmar a detecção de perda: a do SS
        # depende de apto_desde (ver perdeu_prazo).
        srv.deadline_absoluto = tempo + srv.prazo
        return False

    def perdeu_prazo(self, srv, tempo, fila=()):
        # No SS o prazo que importa é o contado de quando ele ficou APTO (apto_desde): o prazo
        # renovado no início de cada período (gancho da base, usado só como chave do EDF) pode
        # vencer com o servidor ocioso, o que não é falha. Perde o prazo o SS que ficou apto
        # (trabalho + capacidade) por `prazo` ticks seguidos sem conseguir gastar a capacidade.
        return (not srv.deadline_perdido and srv.apto_desde is not None
                and tempo >= srv.apto_desde + srv.prazo
                and srv.capacidade_atual > 0 and srv.tarefa_servida is not None)

    def consumir(self, srv, tempo):
        if srv.inicio_ocupacao is None:           # defensivo: normalmente aberto em ao_ficar_apto
            srv.inicio_ocupacao = tempo
        srv.consumo_ocupacao += 1
        super().consumir(srv, tempo)

    def _fechar_intervalo(self, srv):
        """Agenda a reposição do que foi consumido no intervalo e zera os contadores."""
        if srv.consumo_ocupacao > 0:
            srv.reposicoes.append((srv.inicio_ocupacao + srv.periodo, srv.consumo_ocupacao))
        srv.inicio_ocupacao = None
        srv.consumo_ocupacao = 0

    def apos_tick(self, srv, fila, tempo):
        # O servidor executou neste tick: o intervalo acaba se a capacidade zerou ou se não há
        # mais o que atender (nem a tarefa atual nem fila). apto_desde volta a None para que, quando
        # a capacidade for reposta, o simulador veja o servidor "ficar apto" de novo e um NOVO
        # intervalo seja aberto naquele instante (e não herde o início do intervalo anterior).
        if srv.capacidade_atual <= 0 or (srv.tarefa_servida is None and not fila):
            self._fechar_intervalo(srv)
            srv.apto_desde = None

    def repor(self, srv, tempo):
        """SS: aplica as reposições agendadas que já venceram. Cada uma devolve só o que foi
        consumido, Ts depois do início do consumo (cenário 11), diferente da reposição periódica
        do DS."""
        devidas = [r for r in srv.reposicoes if r[0] <= tempo]
        if not devidas:
            return False
        srv.reposicoes = [r for r in srv.reposicoes if r[0] > tempo]
        antes = srv.capacidade_atual
        # min(): a capacidade nunca passa de Cs, mesmo que reposições se acumulem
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
