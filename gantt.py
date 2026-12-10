"""
Eventos registrados no histórico de cada tarefa/servidor.
O Gantt é desenhado exclusivamente a partir desses eventos (nada é "adivinhado"
pela interface), por isso cada acontecimento relevante vira um EventoGantt.
"""

# Catálogo dos tipos de evento (documentação + referência para a interface)
TIPOS_EVENTO = {
    "CHEGADA": "Ativação/criação de uma instância (ou período de um servidor)",
    "EXECUCAO": "Tarefa periódica executando diretamente numa CPU",
    "EXEC_SERVIDOR": "Servidor executando (consumindo capacidade) para atender uma aperiódica/esporádica",
    "EXEC_APERIODICA": "Tarefa aperiódica/esporádica executando por meio de um servidor",
    "FIM": "Término de uma instância",
    "DEADLINE_MISS": "Perda de prazo (a tarefa continua executando até terminar). Num servidor PS/SS: "
                     "chegou ao prazo ainda com capacidade e trabalho, isto é, não executou a tempo",
    "ATIVACAO_IGNORADA": "Nova ativação periódica descartada porque a anterior ainda não terminou",
    "SORTEIO": "A tarefa foi escolhida por sorteio num empate (critério 5 do req. 4.3): na disputa "
               "por CPU ou na fila de aperiódicas; marcado quando ela (re)começa a executar",
    "SUSPENSAO": "Tarefa suspensa (manualmente) neste intervalo",
    "REJEICAO": "Tarefa rejeitada pelo teste de escalonabilidade",
    "REPOSICAO": "Capacidade do servidor reposta",
    "ESGOTADA": "Capacidade do servidor esgotada por completo (consumida até zerar)",
    # Evento próprio (e não "ESGOTADA") porque descartar capacidade que SOBROU (Polling Server,
    # fila vazia) é um fato diferente de gastá-la: o requisito A.2/B exige um elemento gráfico
    # distinto por tipo de evento, e confundir os dois esconderia a regra do PS do usuário.
    "DESCARTE": "Capacidade restante descartada (Polling Server: fila de aperiódicas vazia)",
}


class EventoGantt:
    """Um acontecimento ocorrido no gráfico de Gantt da simulação."""

    def __init__(self, tipo, tempo_inicio, tempo_fim, cpu_id=None,
                 houve_sorteio=False, detalhe=None):
        self.tipo = tipo                    # Um dos tipos de TIPOS_EVENTO
        self.tempo_inicio = tempo_inicio    # Tick em que o evento começa
        self.tempo_fim = tempo_fim          # Tick em que o evento termina (== início para eventos pontuais)
        self.cpu_id = cpu_id                # CPU onde ocorreu (None se não se aplica)
        self.houve_sorteio = houve_sorteio  # Escolhida por sorteio?
        # Informação extra: em EXEC_SERVIDOR é o id da tarefa atendida;
        # em EXEC_APERIODICA é o id do servidor que a atende.
        self.detalhe = detalhe

    def __deepcopy__(self, memo):
        # Um EventoGantt nunca é alterado depois de criado (só se acrescentam eventos novos ao
        # histórico). Por isso o snapshot pode COMPARTILHAR o objeto em vez de copiá-lo: a lista
        # historico_eventos continua sendo copiada (o passado restaurado não vê eventos futuros),
        # mas o custo de cada snapshot deixa de crescer com o número de eventos já registrados
        # vezes o tamanho de cada evento (risco de desempenho apontado no cenário 17).
        return self
