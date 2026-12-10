"""
Teste de escalonabilidade / controle de admissão (Projeto B, req. 3).

Este módulo é composto só de FUNÇÕES PURAS: recebem tarefas e parâmetros do sistema e devolvem
"aceita" ou "rejeita + motivo", sem alterar nada. Isso permite testá-las isoladamente e usar a
mesma lógica em três momentos:
  1. admissão de cada tarefa no instante em que ela é criada (`avaliar`);
  2. edição manual de duração/prazo durante a simulação (`avaliar_edicao`);
  3. troca de algoritmo no meio da simulação (`testar_carga`).

Como cada tipo de tarefa entra na análise
-----------------------------------------
  periódica         carga (C, T, D) = (duração, período, min(prazo, período))
  servidor PS e SS  carga igual à de uma periódica (Cs, Ts): o PS só pede capacidade no início
                    do período e o SS só repõe o que consumiu, então nenhum interfere mais que
                    uma tarefa periódica comum
  servidor DS       carga de periódica COM "jitter": como guarda capacidade, pode executar Cs no
                    fim de um período e mais Cs no início do seguinte (execução "dobrada").
                    Por isso é tratado com custo inflado (EDF/multi-CPU) ou jitter Ts-Cs (RM)
  servidor BS       sem carga garantida: só usa CPUs ociosas, não pode atrasar ninguém
  aperiódica        NÃO entra na análise de carga (rodar via servidor é o que garante que ela
                    não interfere nas periódicas, req. B.1.1); precisa de um servidor para
                    ser aceita e, se tem prazo, de um limite de resposta que caiba nele.
                    Como a fila é GLOBAL e qualquer servidor pode capturar a tarefa (req. B.2.2),
                    o limite usado é o do PIOR servidor com capacidade (ver _avaliar_aperiodica)
  esporádica        idem, e ainda a taxa C/Tmin somada de todas as esporádicas não pode
                    exceder a taxa Cs/Ts dos servidores com capacidade

Os testes de carga são SUFICIENTES (conservadores): se aceitam, há garantia; se rejeitam, pode
haver folga que o teste não consegue provar. Preferiu-se pecar por rejeitar demais a aceitar
um conjunto que perderia prazos, porque o requisito B.3 é justamente impedir esse caso.
"""
import math

from tcb import ESTADOS_INSTANCIA_ATIVA, SEM_PRAZO

# Início do motivo de aceite de uma aperiódica/esporádica COM garantia de prazo. É constante para
# o simulador saber, sem duplicar a lógica, se a tarefa recebeu garantia (TCB.garantida).
MOTIVO_GARANTIDA = "qualquer servidor garante"

EPS = 1e-9   # tolerância numérica: evita rejeitar U = 1.0000000000000002 por erro de ponto flutuante
TIPOS_CARGA = ("PERIODICA", "SERVIDOR_PS", "SERVIDOR_DS", "SERVIDOR_SS")


# ----------------------------------------------------------------------------------------
# Carga periódica (periódicas + servidores PS/DS/SS)
# ----------------------------------------------------------------------------------------
def itens_de_carga(tarefas):
    """(id, C, T, D, eh_ds, eh_servidor) das tarefas que compõem a carga periódica."""
    itens = []
    for t in tarefas:
        if t.tipo not in TIPOS_CARGA:
            continue
        # Instância não terminada na ativação seguinte é descartada (ATIVACAO_IGNORADA), então
        # o prazo efetivo nunca passa do período: usar min(D, T) mantém o teste coerente com o
        # que o motor realmente faz.
        itens.append((str(t.id), t.duracao, t.periodo, min(t.prazo, t.periodo),
                      t.tipo == "SERVIDOR_DS", t.eh_servidor()))
    return itens


def trabalho_pendente(t, relogio):
    """
    Trabalho (em ticks) que a aperiódica/esporádica `t` coloca à frente de quem chegar agora na
    fila FIFO de aperiódicas. Considera três situações que o cálculo antigo ignorava:
      * instância em andamento (PRONTA/EXECUTANDO/SUSPENSA): só o que falta executar;
      * tarefa já ACEITA que chega NESTE tick (estado AGUARDANDO, ingresso == relogio ou instante
        esporádico == relogio): ela ainda não foi ativada, mas entra na fila antes da próxima
        candidata. Sem isto, várias aperiódicas aceitas no mesmo tick enxergavam backlog zero e
        recebiam uma "garantia" falsa (cenário 13 do relatório);
      * ocorrências esporádicas acumuladas (chegadas_pendentes): serão reativadas com o instante de
        chegada ORIGINAL, portanto passam na frente na fila FIFO e precisam entrar no backlog.
    """
    if not t.eh_aperiodica_ou_esporadica():
        return 0
    if t.estado in ESTADOS_INSTANCIA_ATIVA:
        atual = max(0, t.duracao - t.tempo_executado)
    elif t.estado == "AGUARDANDO" and chega_neste_tick(t, relogio):
        atual = t.duracao
    else:
        return 0
    return atual + t.duracao * len(t.chegadas_pendentes)


def chega_neste_tick(t, relogio):
    """True se a aperiódica/esporádica `t` (já aceita) é ativada no tick `relogio`."""
    if t.tipo == "APERIODICA":
        return relogio == t.ingresso
    if t.tipo == "ESPORADICA":
        return relogio in t.instantes_esporadicos
    return False


def _custo_efetivo(C, T, ds):
    # DS pode executar "dobrado" na fronteira do período. O custo inflado C*(2 - C/T) equivale a
    # uma utilização U*(2 - U): é o termo extra que a literatura soma à utilização do DS.
    return C * (2 - C / T) if ds else C


def _tempo_resposta_rm(itens):
    """
    Análise EXATA de tempo de resposta para 1 CPU com prioridades fixas RM:
        R_i = C_i + soma_{j em hp(i)} ceil((R_i + J_j) / T_j) * C_j        (ponto fixo)
    com jitter J_j = Ts - Cs apenas para o DS (execução dobrada); J_j = 0 para os demais.
    Aceita se R_i <= D_i para toda tarefa.

    hp(i) = TODAS as outras tarefas de período <= T_i (e não só as de período menor). Motivo: o
    desempate do escalonador (req. A.4.3) mantém executando quem já está na CPU, então uma tarefa
    de MESMO período pode atrasar a outra em até uma execução. Tratar os pares de períodos
    iguais como mutuamente interferentes mantém o teste seguro nesse empate.
    """
    for i, (ident, C, T, D, _ds, _srv) in enumerate(itens):
        hp = [it for k, it in enumerate(itens) if k != i and it[2] <= T]
        R = C
        while True:
            interferencia = 0
            for _, Cj, Tj, _, dsj, _srvj in hp:
                janela = R + (Tj - Cj) if dsj else R
                interferencia += math.ceil(janela / Tj) * Cj
            novo = C + interferencia
            if novo == R:
                break
            R = novo
            if R > D:      # já estourou: não adianta iterar (a sequência só cresce)
                break
        if R > D:
            return False, f"{ident}: tempo de resposta {R} > prazo {D} (análise de resposta RM)"
    return True, "análise de tempo de resposta RM"


def _janela_interferencia(T, D, eh_servidor):
    """
    Janela em que UMA instância (ou um período de servidor) pode executar, usada para limitar a
    carga que uma tarefa impõe às demais na análise multiprocessada:
      * periódica: [ativação, ativação + D]. Vale enquanto ninguém perdeu prazo, que é a hipótese
        da prova "pelo primeiro prazo perdido" usada por Bertogna-Cirinei-Lipari;
      * servidor PS/DS/SS: o período inteiro [k*Ts, (k+1)*Ts). O DS adia a capacidade para
        qualquer ponto do período e o SS consome em trechos; em todos os casos o consumo
        atribuído a um período nunca passa de Cs e nunca sai dele (a capacidade não acumula).
        Usar Ts no lugar de D cobre a "execução dobrada" do DS sem precisar de jitter.
    """
    return T if eh_servidor else D


def _carga_janela(C, T, janela, L):
    """
    W(L): carga máxima de uma tarefa (C, T) cujas instâncias executam até `janela` ticks após a
    ativação, num intervalo qualquer de L ticks (Bertogna & Cirinei, RTSS 2007):
        N = floor((L + janela - C) / T)
        W = N*C + min(C, L + janela - C - N*T)
    """
    n = (L + janela - C) // T
    return n * C + min(C, L + janela - C - n * T)


def _tempo_resposta_rm_global(itens, m):
    """
    Análise de tempo de resposta para prioridade fixa GLOBAL em m CPUs (Bertogna & Cirinei,
    RTSS 2007, forma para tempo discreto):
        R_k = C_k + floor( (1/m) * soma_{i em hp(k)} min(W_i(R_k), R_k - C_k + 1) )
    Aceita se R_k <= D_k para todas. Como no caso de 1 CPU, hp(k) inclui as tarefas de período
    IGUAL (o desempate "quem já executa continua", req. A.4.3, deixa uma atrasar a outra).

    Por que este teste existe: o limite ABJ (U_max <= m/(3m-2)), único usado antes, rejeitava
    até uma tarefa sozinha com C/T = 0,6 em 2 CPUs e três tarefas de 0,4 em 2 CPUs, conjuntos
    obviamente escalonáveis. O RTA também é SUFICIENTE (se aceita, não há perda de prazo), mas
    muito menos pessimista; o ABJ continua sendo tentado e basta um dos dois aceitar.
    """
    for i, (ident, C, T, D, _ds, _srv) in enumerate(itens):
        hp = [it for k, it in enumerate(itens) if k != i and it[2] <= T]
        R = C
        while True:
            soma = 0
            for _, Cj, Tj, Dj, _dsj, srvj in hp:
                janela = _janela_interferencia(Tj, Dj, srvj)
                soma += min(_carga_janela(Cj, Tj, janela, R), R - C + 1)
            novo = C + soma // m
            if novo == R:
                break
            R = novo
            if R > D:          # a sequência só cresce: já estourou, não adianta iterar
                break
        if R > D:
            return False, (f"{ident}: tempo de resposta {R} > prazo {D} "
                           f"(análise de resposta RM global em {m} CPUs)")
    return True, f"análise de tempo de resposta RM global em {m} CPUs"


def _teste_bcl_edf(itens, m):
    """
    Teste de Bertogna-Cirinei-Lipari (ECRTS 2005, Teorema 7) para EDF GLOBAL em m CPUs.
    Para cada tarefa k, com lambda_k = C_k/D_k e, para cada outra tarefa i,
        N_i    = floor((D_k - D_i) / T_i) + 1
        beta_i = (N_i*C_i + min(C_i, max(0, D_k - N_i*T_i))) / D_k
    o conjunto é escalonável se, para todo k,
        soma_{i != k} min(beta_i, 1 - lambda_k) <  m * (1 - lambda_k), ou
        soma ... == m * (1 - lambda_k) e existe i com 0 < beta_i <= 1 - lambda_k.
    Complementa o GFB: o GFB rejeitava, p.ex., duas tarefas de densidade 0,9 em 2 CPUs.
    Servidores entram com a janela de um período inteiro (ver _janela_interferencia); o DS,
    que pode executar depois do próprio prazo, deixa este teste de fora (fica só o GFB com custo
    inflado), porque o teorema supõe que nenhuma instância executa após o seu prazo.
    """
    if any(ds for *_x, ds, _srv in itens):
        return False, "BCL não se aplica a DS"
    for ident, Ck, Tk, Dk, _ds, _srv in itens:
        lam = Ck / Dk
        folga = 1 - lam
        soma, existe = 0.0, False
        for ident_i, Ci, Ti, Di, _dsi, srvi in itens:
            if ident_i == ident:
                continue
            Di = _janela_interferencia(Ti, Di, srvi)
            n = (Dk - Di) // Ti + 1
            beta = (max(0, n) * Ci + min(Ci, max(0, Dk - max(0, n) * Ti))) / Dk
            soma += min(beta, folga)
            existe = existe or (0 < beta <= folga + EPS)
        limite = m * folga
        if not (soma < limite - EPS or (abs(soma - limite) <= EPS and existe)):
            return False, f"{ident}: interferência {soma:.3f} >= {limite:.3f} (BCL)"
    return True, f"EDF global (BCL) em {m} CPUs"


def testar_carga(itens, num_cpus, algoritmo):
    """Devolve (ok, mensagem) para o conjunto de carga informado."""
    if not itens:
        return True, "sem carga periódica"
    # Condição necessária comum a todos os algoritmos: uma instância precisa caber no seu prazo
    for ident, C, T, D, *_resto in itens:
        if C > D:
            return False, f"{ident}: duração/capacidade {C} maior que o prazo efetivo {D}"

    m = num_cpus
    # Até m itens de carga: no escalonamento GLOBAL cada um sempre encontra uma CPU livre quando
    # está pronto (há no máximo uma instância ativa por tarefa, pois ativação durante instância em
    # andamento é ignorada), então nunca sofre interferência e basta C <= D, já verificado acima.
    # Vale para RM, EDF e qualquer plugin que não deixe CPU ociosa com tarefa pronta (req. A.1.2).
    if len(itens) <= m:
        return True, f"{len(itens)} item(ns) de carga para {m} CPU(s): cada um tem CPU própria e C <= D"

    algoritmo = algoritmo.upper()
    util = [_custo_efetivo(C, T, ds) / T for _, C, T, _, ds, _srv in itens]
    dens = [_custo_efetivo(C, T, ds) / D for _, C, T, D, ds, _srv in itens]

    if algoritmo == "EDF":
        # 1 CPU: soma das densidades <= 1 (exato quando D = T, suficiente quando D < T).
        # m CPUs: condição GFB (Goossens-Funk-Baruah): densidade total <= m - (m-1)*dens_max,
        # ou, se ela falhar, o teste BCL (bem menos pessimista quando há tarefas "pesadas").
        if m == 1:
            total = sum(dens)
            return (total <= 1 + EPS), f"EDF 1 CPU: densidade {total:.3f} {'<=' if total <= 1 + EPS else '>'} 1"
        total, mx = sum(dens), max(dens)
        limite = m - (m - 1) * mx
        if total <= limite + EPS:
            return True, f"EDF global (GFB): densidade {total:.3f} <= {limite:.3f}"
        ok_bcl, msg_bcl = _teste_bcl_edf(itens, m)
        if ok_bcl:
            return True, msg_bcl
        return False, f"EDF global: GFB densidade {total:.3f} > {limite:.3f} e {msg_bcl}"

    if algoritmo == "RM":
        if m == 1:
            return _tempo_resposta_rm(itens)
        # m CPUs: primeiro os limites ABJ (Andersson-Baruah-Jonsson), válidos para D = T:
        #   U_total <= m^2/(3m-2)  e  U_max <= m/(3m-2).
        # Se algum prazo for menor que o período, troca-se a utilização pela DENSIDADE C/D, que
        # só pode aumentar o valor testado (aproximação conservadora). Se o ABJ não aceitar,
        # tenta-se a análise de tempo de resposta global, que é bem menos pessimista.
        prazo_implicito = all(abs(d - u) < EPS for d, u in zip(dens, util))
        base = util if prazo_implicito else dens
        total, mx = sum(base), max(base)
        lim_total, lim_max = m * m / (3 * m - 2), m / (3 * m - 2)
        nome = "U" if prazo_implicito else "densidade"
        if total <= lim_total + EPS and mx <= lim_max + EPS:
            return True, (f"RM global (ABJ): {nome}={total:.3f} (limite {lim_total:.3f}), "
                          f"{nome}max={mx:.3f} (limite {lim_max:.3f})")
        return _tempo_resposta_rm_global(itens, m)

    # Algoritmo carregado por plugin: o simulador não conhece a política, então só dá para
    # exigir a condição NECESSÁRIA universal (a carga cabe nas CPUs).
    total = sum(util)
    return (total <= m + EPS), f"algoritmo {algoritmo}: apenas teste necessário U={total:.3f} <= {m}"


# ----------------------------------------------------------------------------------------
# Admissão de uma tarefa nova
# ----------------------------------------------------------------------------------------
def avaliar(candidata, admitidas, num_cpus, algoritmo, pendentes, relogio=None):
    """
    Decide se 'candidata' pode ser aceita. 'admitidas' = tarefas já aceitas (sem a candidata);
    'pendentes' = aperiódicas/esporádicas que formam a fila à frente dela (ver trabalho_pendente);
    'relogio' = tick atual (necessário para saber quem chega neste mesmo tick).
    Devolve (ok, motivo, avisos). Em caso de aceite, `motivo` descreve o teste que passou.
    """
    if candidata.tipo == "SERVIDOR_BS":
        return True, "BS não possui carga garantida: usa apenas CPUs ociosas", []

    if candidata.tipo in TIPOS_CARGA:
        ok, msg = testar_carga(itens_de_carga(admitidas + [candidata]), num_cpus, algoritmo)
        if not ok:
            return False, f"{msg} (algoritmo {algoritmo})", []
        return True, msg, []

    return _avaliar_aperiodica(candidata, admitidas, pendentes, relogio=relogio)


def _backlog(pendentes, candidata, relogio):
    """
    Trabalho que pode ficar à frente da candidata na fila de aperiódicas. Soma TODAS as
    pendentes: com a fila em EDF, as de prazo maior não ficariam à frente, mas as que já foram
    capturadas por um servidor continuam com ele (atendimento não preemptivo) e a função não
    sabe quais são. Somar todas é um limite superior: nunca garante a mais.
    """
    if relogio is None:      # chamada antiga (sem relógio): só instâncias em andamento
        return sum(max(0, t.duracao - t.tempo_executado) for t in pendentes
                   if t is not candidata and t.estado in ESTADOS_INSTANCIA_ATIVA)
    return sum(trabalho_pendente(t, relogio) for t in pendentes if t is not candidata)


def _restante_e_prazo(t, relogio, tolerar_vencido=False):
    """
    Trabalho que ainda falta e prazo que ainda resta de uma aperiódica/esporádica com instância
    em andamento (None, None se ela ainda não começou: vale então duração e prazo inteiros).

    Prazo já vencido: se a perda já foi registrada no Gantt (deadline_perdido) ou se quem pede é a
    revalidação de OUTRA tarefa (tolerar_vencido), vira SEM_PRAZO: não há mais o que garantir e
    recusar só impediria o usuário de corrigir a situação. Já se a edição da PRÓPRIA tarefa é que
    põe o prazo no passado, o prazo restante fica 0 e a análise recusa: a edição estaria criando
    uma perda de prazo, e o teste de escalonabilidade existe para impedir isso.
    """
    if t.estado not in ESTADOS_INSTANCIA_ATIVA:
        return None, None
    restante = max(0, t.duracao - t.tempo_executado)
    if t.prazo == SEM_PRAZO:
        return restante, SEM_PRAZO
    prazo = t.instante_ativacao + t.prazo - relogio
    if prazo <= 0:
        return restante, (SEM_PRAZO if (t.deadline_perdido or tolerar_vencido) else 0)
    return restante, prazo


def _avaliar_aperiodica(candidata, admitidas, pendentes, restante=None, prazo=None, relogio=None):
    """
    Aperiódica/esporádica: precisa de servidor; se tem prazo, precisa de um limite de resposta.
    `restante`/`prazo` permitem reavaliar uma instância já em andamento (usa o que falta, não os
    valores originais); `candidata` não deve constar em `admitidas`.
    """
    avisos = []
    servidores = [s for s in admitidas if s.eh_servidor()]
    if not servidores:
        return False, "nenhum servidor (BS/PS/DS/SS) admitido para executá-la", avisos
    garantidos = [s for s in servidores if s.tipo != "SERVIDOR_BS"]
    tem_bs = len(garantidos) < len(servidores)

    if candidata.tipo == "ESPORADICA":
        if garantidos:
            # Taxa mínima de chegada (C/Tmin) de todas as esporádicas, contra a taxa Cs/Ts dos
            # servidores com capacidade. Se a taxa pedida passa da oferecida, a fila cresce sem
            # limite e nenhum prazo poderia ser garantido.
            outras = [t for t in admitidas if t.tipo == "ESPORADICA" and t is not candidata]
            carga = candidata.duracao / abs(candidata.periodo) + sum(t.duracao / abs(t.periodo) for t in outras)
            capacidade = sum(s.duracao / s.periodo for s in garantidos)
            if carga > capacidade + EPS:
                return False, (f"carga esporádica {carga:.3f} excede a taxa dos servidores "
                               f"{capacidade:.3f}"), avisos
        else:
            avisos.append("apenas servidor BS: sem garantia de vazão para a esporádica")

    prazo_c = candidata.prazo if prazo is None else prazo
    if prazo_c == SEM_PRAZO:
        # Ela não tem prazo a garantir, mas pode atrasar quem tem: depois de capturada, fica com
        # o servidor até terminar (atendimento não preemptivo), e uma ocorrência futura de
        # esporádica já garantida pode ficar esperando atrás dela. Encontrado no teste de
        # estresse: aperiódica sem prazo de 4 ticks num DS 1/5 fazia a esporádica perder o prazo.
        if garantidos:
            ok, motivo = _protege_esporadicas(candidata, admitidas, pendentes, garantidos, relogio,
                                              candidata.duracao if restante is None else restante)
            if not ok:
                return False, motivo, avisos
        return True, "aperiódica sem prazo: nada a garantir", avisos

    limite = None
    if garantidos:
        trabalho_proprio = candidata.duracao if restante is None else restante
        trabalho = _backlog(pendentes, candidata, relogio) + trabalho_proprio
        # Limite por servidor s: espera até um período para s ser (re)ativado + ceil(trabalho/Cs)
        # períodos para atender tudo, em ordem FIFO. Cada período do servidor termina dentro de
        # Ts porque o próprio servidor passou no teste de carga.
        #
        # Usa-se o MAIOR limite entre os servidores, e não o menor (como antes). Motivo: a fila é
        # global e QUALQUER servidor com capacidade pode capturar a tarefa (req. B.2.2); depois
        # de capturada, só ele a executa. Com o menor limite, uma aperiódica "garantida" pelo
        # servidor rápido podia ser capturada pelo lento e perder o prazo (reproduzido: PS 1/4 e
        # DS 1/40, A1 com prazo 20 aceita e terminada só em t=81).
        trabalho += _ocorrencias_esporadicas(admitidas, candidata, relogio)
        limite = _limite_resposta(trabalho, garantidos)
        if limite <= prazo_c:
            ok, motivo = _protege_esporadicas(candidata, admitidas, pendentes, garantidos, relogio,
                                              trabalho_proprio)
            if ok:
                ok, motivo = _protege_ultrapassadas(candidata, admitidas, pendentes, garantidos,
                                                    relogio, trabalho_proprio, prazo_c)
            if not ok:
                return False, motivo, avisos
            return True, f"{MOTIVO_GARANTIDA} conclusão em até {limite} ticks", avisos
    if tem_bs:
        avisos.append("prazo sem garantia: atendimento apenas em segundo plano (BS)")
        return True, "aceita sem garantia de prazo", avisos
    return False, (f"nenhum servidor garante terminar em {prazo_c} ticks "
                   f"(limite calculado no pior servidor: {limite})"), avisos


def _limite_resposta(trabalho, garantidos):
    """Pior caso (maior limite entre os servidores) para atender `trabalho` ticks em FIFO."""
    return max((math.ceil(trabalho / s.duracao) + 1) * s.periodo for s in garantidos)


def _tem_ocorrencia_futura(t, relogio):
    """Esporádica com ocorrência ainda por chegar (depois do tick atual)."""
    return relogio is not None and any(x > relogio for x in t.instantes_esporadicos)


def _ocorrencias_esporadicas(admitidas, candidata, relogio):
    """
    Uma ocorrência de cada OUTRA esporádica garantida que ainda vai chegar. Ocorrências de
    esporádicas diferentes podem chegar juntas e ficar à frente na fila; o teste de taxa só
    limita a média, não o acúmulo momentâneo, por isso entram aqui no pior caso.
    """
    return sum(t.duracao for t in admitidas
               if t.tipo == "ESPORADICA" and t is not candidata and t.garantida
               and _tem_ocorrencia_futura(t, relogio))


def _protege_esporadicas(candidata, admitidas, pendentes, garantidos, relogio, trabalho_proprio):
    """
    Aceitar a candidata não pode quebrar a garantia de uma esporádica JÁ aceita: as próximas
    ocorrências dela chegam DEPOIS e, pela fila FIFO, esperam o trabalho da candidata.
    Bug encontrado no teste de solidez aleatório: a garantia da esporádica era calculada só no
    ingresso; uma aperiódica admitida depois passava à frente de uma ocorrência futura e a
    esporádica perdia o prazo. Pior caso usado para cada esporádica S garantida com ocorrências
    futuras: backlog atual + candidata + uma ocorrência de cada esporádica garantida (inclusive S).
    """
    if relogio is None:
        return True, ""
    backlog = _backlog(pendentes, candidata, relogio)
    for s_esp in admitidas:
        if not (s_esp.tipo == "ESPORADICA" and s_esp.garantida and s_esp is not candidata
                and _tem_ocorrencia_futura(s_esp, relogio)):
            continue
        trabalho = (backlog + trabalho_proprio + s_esp.duracao
                    + _ocorrencias_esporadicas(admitidas, s_esp, relogio))
        if candidata.tipo == "ESPORADICA":
            trabalho += candidata.duracao      # a candidata também terá ocorrências futuras
        limite = _limite_resposta(trabalho, garantidos)
        if limite > s_esp.prazo:
            return False, (f"aceitá-la faria a esporádica '{s_esp.id}' (já aceita) perder a garantia: "
                           f"ocorrência futura terminaria em até {limite} > prazo {s_esp.prazo}")
    return True, ""


def _protege_ultrapassadas(candidata, admitidas, pendentes, garantidos, relogio, trabalho_proprio,
                           prazo_c):
    """
    Com a fila em EDF (seção 2.8.2), a candidata passa à frente das tarefas já aceitas que têm
    deadline absoluto MAIOR que o dela. Cada uma dessas que recebeu garantia precisa continuar
    garantida com o trabalho da candidata somado ao que já está à frente dela; senão a admissão
    da candidata quebraria uma promessa já feita, e a candidata é recusada.
    Tarefas sem prazo não têm o que garantir; empate de deadline mantém a ordem de chegada
    (FIFO), então quem já estava na fila continua à frente.
    """
    if relogio is None or prazo_c == SEM_PRAZO:
        return True, ""
    fim_candidata = relogio + prazo_c
    extra_candidata = candidata.duracao if candidata.tipo == "ESPORADICA" else 0
    for x in pendentes:
        if x is candidata or not x.garantida or x.prazo == SEM_PRAZO:
            continue
        restante, prazo_x = _restante_e_prazo(x, relogio, tolerar_vencido=True)
        if restante is None:                    # aceita e chegando neste tick
            restante, prazo_x = x.duracao, x.prazo
        if prazo_x == SEM_PRAZO or relogio + prazo_x <= fim_candidata:
            continue                            # x continua à frente da candidata
        trabalho = (sum(trabalho_pendente(t, relogio) for t in pendentes
                        if t is not x and t is not candidata)
                    + restante + trabalho_proprio + extra_candidata
                    + _ocorrencias_esporadicas(admitidas, x, relogio))
        limite = _limite_resposta(trabalho, garantidos)
        if limite > prazo_x:
            return False, (f"pela fila EDF ela passaria à frente de '{x.id}' (já aceita), que "
                           f"terminaria em até {limite} ticks > prazo restante {prazo_x}")
    return True, ""


# ----------------------------------------------------------------------------------------
# Edição manual durante a simulação
# ----------------------------------------------------------------------------------------
def _revalidar_dependentes(admitidas, pendentes, relogio):
    """
    Depois que um SERVIDOR muda (capacidade/prazo), toda aperiódica/esporádica aceita que
    dependia da garantia dele precisa continuar garantida. Devolve (ok, motivo).
    """
    for dep in admitidas:
        if not dep.eh_aperiodica_ou_esporadica():
            continue
        restante, prazo = _restante_e_prazo(dep, relogio, tolerar_vencido=True)
        outras = [t for t in admitidas if t is not dep]
        ok, motivo, _ = _avaliar_aperiodica(dep, outras, pendentes, restante, prazo, relogio)
        if not ok:
            return False, f"a alteração deixaria '{dep.id}' sem garantia: {motivo}"
    return True, ""


def avaliar_edicao(tcb, admitidas, pendentes, num_cpus, algoritmo, relogio):
    """
    Reavalia uma tarefa JÁ ACEITA depois de ter duração/prazo alterados manualmente.
    `tcb` já traz os valores novos e `admitidas` contém todas as tarefas vivas, inclusive ela.
    Devolve (ok, mensagem); se ok for False o chamador desfaz a alteração.

    Cobre os três casos em que uma edição pode quebrar uma garantia já dada:
      * periódica ou servidor PS/DS/SS: refaz o teste de carga com o conjunto todo;
      * servidor: confere ainda se as aperiódicas/esporádicas aceitas seguem garantidas;
      * aperiódica/esporádica: refaz a análise de resposta/taxa com o que ainda falta executar.
    """
    if tcb.tipo == "SERVIDOR_BS":
        return True, "BS não possui carga garantida"
    if tcb.tipo in TIPOS_CARGA:
        ok, msg = testar_carga(itens_de_carga(admitidas), num_cpus, algoritmo)
        if not ok:
            return False, msg
        if tcb.eh_servidor():
            ok, motivo = _revalidar_dependentes(admitidas, pendentes, relogio)
            if not ok:
                return False, motivo
        return True, msg
    restante, prazo = _restante_e_prazo(tcb, relogio)
    outras = [t for t in admitidas if t is not tcb]
    ok, motivo, _ = _avaliar_aperiodica(tcb, outras, pendentes, restante, prazo, relogio)
    return ok, motivo
