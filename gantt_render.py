"""
Modelo do gráfico de Gantt, independente de interface.

Primeiro o gráfico é descrito como uma lista de "primitivas" (retângulos, linhas, textos...).
Depois a MESMA lista é desenhada no Canvas do Tkinter e exportada para SVG, garantindo que
a tela e o arquivo sejam idênticos (e que a exportação não seja um "print" da janela, req. A.2.4).

Eixo Y (req. A.2.5): as tarefas são ordenadas por ID crescente e a linha de índice 0 (menor ID)
é desenhada EMBAIXO, encostada no eixo do tempo; cada ID maior fica uma linha acima.

Como se lê a execução de servidores (req. B.4), sempre com um padrão de preenchimento próprio:
  * linha do SERVIDOR: bloco hachurado, rótulo "→ X" = tarefa X que ele está atendendo;
  * linha da APERIÓDICA/ESPORÁDICA: bloco sólido com borda grossa tracejada, rótulo "← S" =
    servidor S que a atende;
  * painel das CPUs: o mesmo bloco de borda tracejada, com a tarefa e o servidor.
A seta no rótulo deixa a direção do vínculo explícita, sem depender de ler cores.
"""
from xml.sax.saxutils import escape

from tcb import chave_ordenacao_id

CELL_W, CELL_H, MARG_X, MARG_Y = 36, 64, 110, 40
# Faixa livre acima e abaixo de cada barra, DENTRO da linha da tarefa, onde ficam os marcadores
# (chegada, rejeição, esgotada, descarte em cima; fim, reposição, ativação ignorada embaixo).
# Antes a barra ocupava a linha quase inteira e esses marcadores invadiam a linha vizinha: a
# reposição do sS1 aparecia na linha do Ps02 e a rejeição da A01 parecia ser da a2.
MARGEM_MARCADOR = 15
# Altura das linhas do painel de CPUs: ali não há marcadores, então não precisa da faixa extra.
CELL_H_CPU = 40

TIPOS_BLOCO = ("EXECUCAO", "EXEC_SERVIDOR", "EXEC_APERIODICA", "SUSPENSAO")
TIPOS_MARCADOR = ("CHEGADA", "FIM", "DEADLINE_MISS", "ATIVACAO_IGNORADA",
                  "SORTEIO", "REJEICAO", "REPOSICAO", "ESGOTADA", "DESCARTE")

ITENS_LEGENDA = [
    ("bloco", "EXECUCAO", "Execução (periódica)"),
    ("bloco", "EXEC_SERVIDOR", "Servidor (→ tarefa atendida)"),
    ("bloco", "EXEC_APERIODICA", "Aperiód./esporád. (← servidor)"),
    ("bloco", "SUSPENSAO", "Tarefa suspensa"),
    ("bloco", "CPU_OFF", "CPU desligada"),
    ("marc", "CHEGADA", "Chegada / ativação"),
    ("marc", "FIM", "Fim de execução"),
    ("marc", "DEADLINE_MISS", "Perda de deadline"),
    ("marc", "ATIVACAO_IGNORADA", "Ativação ignorada"),
    ("marc", "SORTEIO", "Sorteio (desempate)"),
    ("marc", "REJEICAO", "Rejeitada (escalonab.)"),
    ("marc", "REPOSICAO", "Reposição de capacidade"),
    ("marc", "ESGOTADA", "Capacidade esgotada"),
    ("marc", "DESCARTE", "Capacidade descartada (PS)"),
]


def rotulo_tarefa(tid):
    """Rótulo exibido de uma tarefa: o PRÓPRIO ID do arquivo. Antes um ID numérico ('15') virava
    'T15' no Gantt, mas o log, os avisos e o arquivo continuavam dizendo '15', e o usuário via
    dois nomes para a mesma tarefa. Os IDs ficam à esquerda do eixo Y e os números do tempo
    embaixo do eixo X, então não há como confundi-los."""
    return str(tid)


# ------------------------------------------------------------------ primitivas
def _cor(c):
    c = str(c)
    return c if c.startswith("#") else f"#{c}"


def _contraste(cor):
    # Preto ou branco, conforme a luminosidade do fundo
    try:
        h = cor.lstrip("#")
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        return "#000000" if 0.299 * r + 0.587 * g + 0.114 * b > 140 else "#ffffff"
    except ValueError:
        return "#000000"


def _rect(x0, y0, x1, y1, fill=None, outline="#000000", largura=1, dash=None):
    return {"t": "rect", "x0": x0, "y0": y0, "x1": x1, "y1": y1,
            "fill": fill, "outline": outline, "w": largura, "dash": dash}


def _linha(x0, y0, x1, y1, cor="#000000", largura=1, dash=None):
    return {"t": "line", "x0": x0, "y0": y0, "x1": x1, "y1": y1, "cor": cor, "w": largura, "dash": dash}


def _texto(x, y, txt, cor="#000000", tam=9, negrito=False, ancora="center"):
    return {"t": "text", "x": x, "y": y, "txt": txt, "cor": cor, "tam": tam, "b": negrito, "a": ancora}


def _poly(pontos, fill, outline=None):
    """Primitiva de polígono (usada nos ícones). Desenhada igual no Canvas e no SVG, o que garante
    que a imagem exportada é idêntica à tela."""
    return {"t": "poly", "pts": pontos, "fill": fill, "outline": outline or fill}


def _oval(x0, y0, x1, y1, fill=None, outline="#000000", largura=1):
    return {"t": "oval", "x0": x0, "y0": y0, "x1": x1, "y1": y1, "fill": fill, "outline": outline, "w": largura}


def _seta(prims, x, y_ini, y_fim, cor, dash=None):
    # Linha + ponta triangular apontando de y_ini para y_fim
    prims.append(_linha(x, y_ini, x, y_fim, cor, 2, dash))
    s = 1 if y_fim > y_ini else -1
    prims.append(_poly([(x, y_fim), (x - 3, y_fim - 4 * s), (x + 3, y_fim - 4 * s)], cor))


def _hachura(x0, y0, x1, y1, passo=7):
    """Diagonais recortadas ao retângulo (preenchimento listrado, portátil entre SOs)."""
    linhas, h, k = [], y1 - y0, -(y1 - y0)
    while k < x1 - x0:
        ax, ay, bx, by = x0 + k, y1, x0 + k + h, y0
        if ax < x0:
            ay -= x0 - ax
            ax = x0
        if bx > x1:
            by += bx - x1
            bx = x1
        if ax < bx:
            linhas.append((ax, ay, bx, by))
        k += passo
    return linhas


def _pontos(x0, y0, x1, y1, passo=6):
    """Pontos de preenchimento pontilhado, usados no estado SUSPENSA (req. A.2.1: preto com
    preenchimento diferente do sólido)."""
    pts, y = [], y0 + 3
    while y < y1 - 1:
        x = x0 + 3
        while x < x1 - 1:
            pts.append((x, y))
            x += passo
        y += passo
    return pts


def _bloco(prims, tipo, x0, y0, x1, y1, cor="#9e9e9e", rot1="", rot2=""):
    """Bloco de execução; cada tipo tem um preenchimento/borda próprio."""
    cor = _cor(cor)
    txt = _contraste(cor)
    if tipo == "EXECUCAO":                         # sólido
        prims.append(_rect(x0, y0, x1, y1, cor))
    elif tipo == "EXEC_SERVIDOR":                  # hachurado
        prims.append(_rect(x0, y0, x1, y1, cor))
        for a, b, c, d in _hachura(x0, y0, x1, y1):
            prims.append(_linha(a, b, c, d, txt, 1))
        if rot1 or rot2:
            # "Placa" na cor do bloco atrás do texto: sem ela as listras cortam as letras
            px, py = (x0 + x1) / 2, (y0 + y1) / 2
            prims.append(_rect(px - 15, py - 11, px + 15, py + 11, cor, cor, 1))
    elif tipo == "EXEC_APERIODICA":                # sólido com borda grossa tracejada
        prims.append(_rect(x0, y0, x1, y1, cor, "#000000", 3, (4, 2)))
    elif tipo == "SUSPENSAO":                      # preto pontilhado
        prims.append(_rect(x0, y0, x1, y1, "#000000", "#000000", 1, (2, 2)))
        for cx, cy in _pontos(x0, y0, x1, y1):
            prims.append(_oval(cx - 1, cy - 1, cx + 1, cy + 1, "#ffffff", "#ffffff"))
        txt = "#ffffff"
    elif tipo == "CPU_OFF":                        # cinza
        prims.append(_rect(x0, y0, x1, y1, "#d9d9d9", "#8c8c8c"))
        txt, rot1 = "#555555", rot1 or "off"
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    if rot1 and rot2:
        prims.append(_texto(cx, cy - 6, rot1, txt, 7, True))
        prims.append(_texto(cx, cy + 6, rot2, txt, 6, False))
    elif rot1:
        prims.append(_texto(cx, cy, rot1, txt, 7, True))


def _marcador(prims, tipo, x, y0, y1):
    """Marcador pontual no instante x (borda esquerda do tick), na linha cujo topo é y0 e base y1."""
    if tipo == "CHEGADA":
        _seta(prims, x + 5, y0 - 14, y0 - 2, "#008000")
    elif tipo == "FIM":
        _seta(prims, x + 5, y1 + 12, y1 + 2, "#0000ff")
    elif tipo == "DEADLINE_MISS":
        prims.append(_linha(x, y0 - 4, x, y1 + 4, "#ff0000", 2))
        prims.append(_linha(x - 4, y0 - 12, x + 4, y0 - 4, "#ff0000", 2))
        prims.append(_linha(x + 4, y0 - 12, x - 4, y0 - 4, "#ff0000", 2))
    elif tipo == "ATIVACAO_IGNORADA":
        _seta(prims, x + 5, y1 + 12, y1 + 2, "#ff8c00", (2, 2))
    elif tipo == "SORTEIO":
        # Fundo branco com borda: o "S" roxo direto sobre a barra (p.ex. azul) ficava invisível
        cy = (y0 + y1) / 2
        prims.append(_oval(x + 2, cy - 7, x + 16, cy + 7, "#ffffff", "#800080", 1))
        prims.append(_texto(x + 9, cy, "S", "#800080", 9, True))
    elif tipo == "REJEICAO":
        prims.append(_oval(x - 5, y0 - 13, x + 5, y0 - 3, None, "#8b0000", 2))
        prims.append(_linha(x - 3.5, y0 - 11.5, x + 3.5, y0 - 4.5, "#8b0000", 2))
    elif tipo == "REPOSICAO":
        prims.append(_poly([(x, y1 + 3), (x + 5, y1 + 8), (x, y1 + 13), (x - 5, y1 + 8)], "#009688"))
    elif tipo == "DESCARTE":                       # quadrado vazado com X: capacidade jogada fora
        prims.append(_rect(x - 4, y0 - 12, x + 4, y0 - 4, None, "#795548", 2))
        prims.append(_linha(x - 4, y0 - 12, x + 4, y0 - 4, "#795548", 1))
        prims.append(_linha(x + 4, y0 - 12, x - 4, y0 - 4, "#795548", 1))
    elif tipo == "ESGOTADA":
        prims.append(_rect(x - 4, y0 - 12, x + 4, y0 - 4, "#795548", "#795548"))


# -------------------------------------------------------------------- gráfico
def construir_gantt(tarefas, cpus_info, tick_atual, cell_w=CELL_W, cell_h=CELL_H,
                    marg_x=MARG_X, marg_y=MARG_Y):
    """
    tarefas: {id: TCB}; cpus_info: [{id, ticks_desligada, tempo_desligado}].
    Devolve (primitivas, largura, altura, x do tick atual).
    """
    prims = []
    ids = sorted(tarefas, key=chave_ordenacao_id)
    n = len(ids)
    linha = {tid: n - 1 - i for i, tid in enumerate(ids)}   # menor ID = linha de baixo
    n_ticks = tick_atual + 1
    multi_cpu = len(cpus_info) > 1
    largura = marg_x + n_ticks * cell_w + 60
    y_eixo = marg_y + n * cell_h
    y_cpu = y_eixo + 50
    altura = y_cpu + len(cpus_info) * CELL_H_CPU + 30

    def xt(t):
        """Converte um tick em coordenada x do desenho."""
        return marg_x + t * cell_w

    # Grade e eixo do tempo (rótulos nas fronteiras dos ticks)
    for r in range(n + 1):
        prims.append(_linha(marg_x, marg_y + r * cell_h, xt(n_ticks), marg_y + r * cell_h, "#dddddd"))
    for t in range(n_ticks + 1):
        prims.append(_linha(xt(t), marg_y, xt(t), y_eixo, "#eeeeee"))
        prims.append(_linha(xt(t), y_eixo, xt(t), y_eixo + 5, "#444444"))
        prims.append(_texto(xt(t), y_eixo + 15, str(t), "#000000", 8))
    prims.append(_linha(marg_x, y_eixo, xt(n_ticks) + 20, y_eixo, "#000000", 2))
    prims.append(_texto(xt(n_ticks) + 22, y_eixo, "t", "#000000", 9, True, "w"))

    cpu_tick = {}   # (cpu, tick) -> (id da tarefa, cor)
    for tid in ids:
        tcb = tarefas[tid]
        y0 = marg_y + linha[tid] * cell_h + MARGEM_MARCADOR
        y1 = marg_y + (linha[tid] + 1) * cell_h - MARGEM_MARCADOR
        prims.append(_texto(marg_x - 32, (y0 + y1) / 2, rotulo_tarefa(tid), "#000000", 10, True, "e"))
        prims.append(_rect(marg_x - 26, y0 + 8, marg_x - 8, y1 - 8, _cor(tcb.cor), "#000000"))

        for ev in tcb.historico_eventos:
            if ev.tipo in TIPOS_BLOCO:
                for t in range(ev.tempo_inicio, ev.tempo_fim):
                    rot1 = f"C{ev.cpu_id}" if (multi_cpu and ev.cpu_id is not None) else ""
                    rot2 = ""
                    if ev.detalhe is not None:
                        # → servidor atende a tarefa X;  ← tarefa é atendida pelo servidor S
                        seta = "→" if ev.tipo == "EXEC_SERVIDOR" else "←"
                        rot2 = seta + rotulo_tarefa(ev.detalhe)
                    _bloco(prims, ev.tipo, xt(t), y0, xt(t) + cell_w, y1, tcb.cor, rot1, rot2)
                    if ev.tipo in ("EXECUCAO", "EXEC_APERIODICA"):
                        via = ev.detalhe if ev.tipo == "EXEC_APERIODICA" else None
                        cpu_tick[(ev.cpu_id, t)] = (tid, tcb.cor, via)
        # Marcadores DEPOIS de todas as barras da tarefa: o evento SORTEIO é gravado antes do
        # bloco de execução do mesmo tick e, desenhado primeiro, ficava escondido atrás da barra.
        for ev in tcb.historico_eventos:
            if ev.tipo in TIPOS_MARCADOR:
                _marcador(prims, ev.tipo, xt(ev.tempo_inicio), y0, y1)

    # Painel dos processadores: quem executa em cada CPU e os períodos desligada
    prims.append(_texto(8, y_cpu - 12, "Processadores", "#000000", 9, True, "w"))
    for i, info in enumerate(cpus_info):
        y0 = y_cpu + i * CELL_H_CPU + 3
        y1 = y0 + CELL_H_CPU - 6
        prims.append(_texto(marg_x - 8, (y0 + y1) / 2 - 6, f"CPU {info['id']}", "#000000", 9, True, "e"))
        removida = info.get("removida_em")
        sub = f"off: {info['tempo_desligado']}" if removida is None else f"removida t={removida}"
        prims.append(_texto(marg_x - 8, (y0 + y1) / 2 + 7, sub, "#555555", 7, False, "e"))
        if removida is not None:
            # A partir da remoção a CPU não existe mais: linha tracejada marca o instante
            prims.append(_linha(xt(removida), y0, xt(removida), y1, "#555555", 2, (3, 2)))
        for t in range(n_ticks):
            if t in info["ticks_desligada"]:
                _bloco(prims, "CPU_OFF", xt(t), y0, xt(t) + cell_w, y1)
            elif (info["id"], t) in cpu_tick:
                tid, cor, via = cpu_tick[(info["id"], t)]
                if via is None:
                    _bloco(prims, "EXECUCAO", xt(t), y0, xt(t) + cell_w, y1, cor, rotulo_tarefa(tid))
                else:
                    # Tarefa atendida por servidor: mesmo estilo (borda tracejada) das linhas de
                    # tarefa e o servidor no rótulo, para o painel de CPU dizer QUEM está atendendo.
                    _bloco(prims, "EXEC_APERIODICA", xt(t), y0, xt(t) + cell_w, y1, cor,
                           rotulo_tarefa(tid), "←" + rotulo_tarefa(via))
    return prims, largura, altura, xt(tick_atual)


def construir_legenda(x0, y0, colunas=1, larg_coluna=220, alt_item=22):
    """Legenda desenhada com as mesmas primitivas do gráfico. Devolve (primitivas, altura)."""
    prims = []
    linhas = -(-len(ITENS_LEGENDA) // colunas)
    for i, (grupo, tipo, descricao) in enumerate(ITENS_LEGENDA):
        x = x0 + (i // linhas) * larg_coluna
        y = y0 + (i % linhas) * alt_item
        if grupo == "bloco":
            _bloco(prims, tipo, x, y + 3, x + 30, y + 19, "#9e9e9e")
        else:
            _marcador(prims, tipo, x + 6, y + 16, y + 6)   # linha virtual comprimida na altura do item
        prims.append(_texto(x + 38, y + 11, descricao, "#000000", 8, False, "w"))
    return prims, linhas * alt_item + 4


# ---------------------------------------------------------------- renderizadores
def desenhar_no_canvas(canvas, prims):
    """Desenha as primitivas num tkinter.Canvas."""
    for p in prims:
        t = p["t"]
        if t == "rect":
            canvas.create_rectangle(p["x0"], p["y0"], p["x1"], p["y1"], fill=p["fill"] or "",
                                    outline=p["outline"] or "", width=p["w"], dash=p["dash"])
        elif t == "line":
            canvas.create_line(p["x0"], p["y0"], p["x1"], p["y1"], fill=p["cor"], width=p["w"], dash=p["dash"])
        elif t == "text":
            canvas.create_text(p["x"], p["y"], text=p["txt"], fill=p["cor"], anchor=p["a"],
                               font=("Arial", p["tam"], "bold" if p["b"] else "normal"))
        elif t == "poly":
            flat = [c for pt in p["pts"] for c in pt]
            canvas.create_polygon(*flat, fill=p["fill"], outline=p["outline"])
        elif t == "oval":
            canvas.create_oval(p["x0"], p["y0"], p["x1"], p["y1"], fill=p["fill"] or "",
                               outline=p["outline"], width=p["w"])


def _dash_svg(d):
    """Converte o padrão de tracejado das primitivas para o atributo stroke-dasharray do SVG."""
    return f' stroke-dasharray="{",".join(str(v) for v in d)}"' if d else ""


def gerar_svg(prims, largura, altura, titulo="Gráfico de Gantt - Simulador SO"):
    """Converte as primitivas em um documento SVG completo."""
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{largura}" height="{altura}" '
           f'viewBox="0 0 {largura} {altura}">',
           f'<rect width="{largura}" height="{altura}" fill="#ffffff"/>',
           f'<text x="10" y="22" font-size="15" font-weight="bold" font-family="sans-serif">{escape(titulo)}</text>']
    ancora = {"center": "middle", "e": "end", "w": "start"}
    for p in prims:
        t = p["t"]
        if t == "rect":
            out.append(f'<rect x="{p["x0"]}" y="{p["y0"]}" width="{p["x1"] - p["x0"]}" height="{p["y1"] - p["y0"]}" '
                       f'fill="{p["fill"] or "none"}" stroke="{p["outline"] or "none"}" '
                       f'stroke-width="{p["w"]}"{_dash_svg(p["dash"])}/>')
        elif t == "line":
            out.append(f'<line x1="{p["x0"]}" y1="{p["y0"]}" x2="{p["x1"]}" y2="{p["y1"]}" stroke="{p["cor"]}" '
                       f'stroke-width="{p["w"]}"{_dash_svg(p["dash"])}/>')
        elif t == "text":
            out.append(f'<text x="{p["x"]}" y="{p["y"]}" fill="{p["cor"]}" font-size="{p["tam"] + 1}" '
                       f'font-weight="{"bold" if p["b"] else "normal"}" font-family="sans-serif" '
                       f'text-anchor="{ancora[p["a"]]}" dominant-baseline="central">{escape(p["txt"])}</text>')
        elif t == "poly":
            pts = " ".join(f"{x},{y}" for x, y in p["pts"])
            out.append(f'<polygon points="{pts}" fill="{p["fill"]}" stroke="{p["outline"]}"/>')
        elif t == "oval":
            out.append(f'<ellipse cx="{(p["x0"] + p["x1"]) / 2}" cy="{(p["y0"] + p["y1"]) / 2}" '
                       f'rx="{(p["x1"] - p["x0"]) / 2}" ry="{(p["y1"] - p["y0"]) / 2}" '
                       f'fill="{p["fill"] or "none"}" stroke="{p["outline"]}" stroke-width="{p["w"]}"/>')
    out.append("</svg>")
    return "\n".join(out)
