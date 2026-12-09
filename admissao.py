"""
Teste de escalonabilidade / controle de admissão (Projeto B, req. 3).

Executado ANTES de qualquer tarefa ser aceita, para todos os tipos:
  - periódicas e servidores PS/DS/SS entram na análise de carga (RM ou EDF);
  - o BS não tem carga garantida (usa só o tempo ocioso);
  - aperiódicas/esporádicas dependem dos servidores já admitidos.

Os testes são SUFICIENTES (conservadores): se aceitam, há garantia; se rejeitam,
pode haver folga que o teste não consegue provar.
"""
import math

from tcb import SEM_PRAZO

EPS = 1e-9
TIPOS_CARGA = ("PERIODICA", "SERVIDOR_PS", "SERVIDOR_DS", "SERVIDOR_SS")


def itens_de_carga(tarefas):
    """(id, C, T, D, eh_ds) das tarefas que compõem a carga periódica."""
    itens = []
    for t in tarefas:
        if t.tipo not in TIPOS_CARGA:
            continue
        # Instância não terminada na ativação seguinte é descartada: prazo efetivo <= período
        itens.append((str(t.id), t.duracao, t.periodo, min(t.prazo, t.periodo), t.tipo == "SERVIDOR_DS"))
    return itens


def _custo_efetivo(C, T, ds):
    # DS pode executar "dobrado" na fronteira do período; custo inflado: C*(2 - C/T)
    return C * (2 - C / T) if ds else C


def _tempo_resposta_rm(itens):
    """Análise exata de tempo de resposta (1 CPU, prioridades RM). DS entra com jitter Ts-Cs."""
    ordem = sorted(itens, key=lambda i: (i[2], i[3]))
    for k, (ident, C, T, D, _) in enumerate(ordem):
        R = C
        while True:
            interferencia = 0
            for _, Cj, Tj, _, dsj in ordem[:k]:
                janela = R + (Tj - Cj) if dsj else R
                interferencia += math.ceil(janela / Tj) * Cj
            novo = C + interferencia
            if novo == R:
                break
            R = novo
            if R > D:
                break
        if R > D:
            return False, f"{ident}: tempo de resposta {R} > prazo {D} (análise de resposta RM)"
    return True, "análise de tempo de resposta RM"


def testar_carga(itens, num_cpus, algoritmo):
    """Devolve (ok, mensagem) para o conjunto de carga informado."""
    if not itens:
        return True, "sem carga periódica"
    for ident, C, T, D, _ in itens:
        if C > D:
            return False, f"{ident}: duração/capacidade {C} maior que o prazo efetivo {D}"

    m = num_cpus
    algoritmo = algoritmo.upper()
    util = [_custo_efetivo(C, T, ds) / T for _, C, T, _, ds in itens]
    dens = [_custo_efetivo(C, T, ds) / D for _, C, T, D, ds in itens]

    if algoritmo == "EDF":
        if m == 1:
            total = sum(dens)
            return (total <= 1 + EPS), f"EDF 1 CPU: densidade {total:.3f} {'<=' if total <= 1 + EPS else '>'} 1"
        total, mx = sum(dens), max(dens)
        limite = m - (m - 1) * mx
        ok = total <= limite + EPS
        return ok, f"EDF global (GFB): densidade {total:.3f} {'<=' if ok else '>'} {limite:.3f}"

    if algoritmo == "RM":
        if m == 1:
            return _tempo_resposta_rm(itens)
        total, mx = sum(util), max(util)
        lim_total, lim_max = m * m / (3 * m - 2), m / (3 * m - 2)
        ok = total <= lim_total + EPS and mx <= lim_max + EPS
        return ok, (f"RM global (ABJ): U={total:.3f} (limite {lim_total:.3f}), "
                    f"Umax={mx:.3f} (limite {lim_max:.3f})")

    # Algoritmo carregado por plugin: só dá para exigir o teste necessário
    total = sum(util)
    return (total <= m + EPS), f"algoritmo {algoritmo}: apenas teste necessário U={total:.3f} <= {m}"


def avaliar(candidata, admitidas, num_cpus, algoritmo, pendentes):
    """
    Decide se 'candidata' pode ser aceita. 'admitidas' = tarefas já aceitas (sem a candidata);
    'pendentes' = aperiódicas/esporádicas com instância em andamento.
    Devolve (ok, motivo, avisos).
    """
    if candidata.tipo == "SERVIDOR_BS":
        return True, "BS não possui carga garantida: usa apenas CPUs ociosas", []

    if candidata.tipo in TIPOS_CARGA:
        ok, msg = testar_carga(itens_de_carga(admitidas + [candidata]), num_cpus, algoritmo)
        if not ok:
            return False, f"teste de escalonabilidade ({algoritmo}) falhou: {msg}", []
        return True, msg, []

    return _avaliar_aperiodica(candidata, admitidas, pendentes)


def _avaliar_aperiodica(candidata, admitidas, pendentes):
    avisos = []
    servidores = [s for s in admitidas if s.eh_servidor()]
    if not servidores:
        return False, "nenhum servidor (BS/PS/DS/SS) admitido para executá-la", avisos
    garantidos = [s for s in servidores if s.tipo != "SERVIDOR_BS"]
    tem_bs = len(garantidos) < len(servidores)

    if candidata.tipo == "ESPORADICA":
        if garantidos:
            # A carga esporádica (C/Tmin) não pode exceder a taxa dos servidores com capacidade
            carga = candidata.duracao / abs(candidata.periodo) + sum(
                t.duracao / abs(t.periodo) for t in admitidas if t.tipo == "ESPORADICA")
            capacidade = sum(s.duracao / s.periodo for s in garantidos)
            if carga > capacidade + EPS:
                return False, (f"carga esporádica {carga:.3f} excede a taxa dos servidores "
                               f"{capacidade:.3f}"), avisos
        else:
            avisos.append("apenas servidor BS: sem garantia de vazão para a esporádica")

    if candidata.prazo == SEM_PRAZO:
        return True, "aperiódica sem prazo: nada a garantir", avisos

    melhor = None
    if garantidos:
        backlog = sum(max(0, t.duracao - t.tempo_executado) for t in pendentes if t is not candidata)
        trabalho = backlog + candidata.duracao
        # Pior caso: espera até um período + ceil(trabalho/Cs) períodos de servidor
        melhor = min((math.ceil(trabalho / s.duracao) + 1) * s.periodo for s in garantidos)
        if melhor <= candidata.prazo:
            return True, f"servidor garante conclusão em até {melhor} ticks", avisos
    if tem_bs:
        avisos.append("prazo sem garantia: atendimento apenas em segundo plano (BS)")
        return True, "aceita sem garantia de prazo", avisos
    return False, (f"nenhum servidor garante terminar em {candidata.prazo} ticks "
                   f"(melhor limite calculado: {melhor})"), avisos
