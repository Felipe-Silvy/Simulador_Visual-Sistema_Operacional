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
    "DEADLINE_MISS": "Perda de prazo (a tarefa continua executando até terminar)",
    "ATIVACAO_IGNORADA": "Nova ativação periódica descartada porque a anterior ainda não terminou",
    "SORTEIO": "A tarefa foi escolhida por sorteio num empate (critério 5 do req. 4.3)",
    "SUSPENSAO": "Tarefa suspensa (manualmente) neste intervalo",
    "REJEICAO": "Tarefa rejeitada pelo teste de escalonabilidade",
    "REPOSICAO": "Capacidade do servidor reposta",
    "ESGOTADA": "Capacidade do servidor esgotada (ou descartada, no Polling Server)",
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
