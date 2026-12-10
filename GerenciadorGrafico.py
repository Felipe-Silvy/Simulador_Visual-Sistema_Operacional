import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from escalonador import ESCALONADORES
from gantt_render import (construir_gantt, construir_legenda, desenhar_no_canvas,
                          gerar_svg, rotulo_tarefa)
from leitor import ALGORITMO_PADRAO, CPUS_PADRAO, PALETA_PADRAO, QUANTUM_PADRAO
from tcb import SEM_PRAZO, chave_ordenacao_id

NOMES_TIPO = {"PERIODICA": "Periódica", "APERIODICA": "Aperiódica", "ESPORADICA": "Esporádica",
              "SERVIDOR_BS": "Servidor BS", "SERVIDOR_PS": "Servidor PS",
              "SERVIDOR_DS": "Servidor DS", "SERVIDOR_SS": "Servidor SS"}
ESTADOS_EDITAVEIS = ["AGUARDANDO", "PRONTA", "EXECUTANDO", "SUSPENSA", "TERMINADA", "NOVA", "REJEITADA"]


class GerenciadorGrafico:
    """
    Interface Tkinter: Gantt, tabela TCB, log, painel do depurador e controle da simulação.
    Não contém lógica de simulação: tudo chega por callbacks ligados no main.py e o estado a
    desenhar chega pronto (EstadoGUI), o que mantém a GUI desacoplada do motor.

    O LOG da simulação (admissões, rejeições do teste de escalonabilidade, edições) é um painel
    fixo, não uma caixa de diálogo: rejeitar uma tarefa é um resultado normal da simulação, não
    uma falha da interface, então não deve interromper o usuário nem a animação "Play".
    """

    def __init__(self, titulo="Simulador de SO - Dashboard", largura=1280, altura=820):
        """Cria a janela principal. A interface não conhece o simulador: só chama os callbacks on_*
        que o controlador (main.py) preenche. Assim o motor fica separado da apresentação e pode
        ser testado sem abrir janela."""
        self.root = tk.Tk()
        self.root.title(titulo)
        self.root.geometry(f"{largura}x{altura}")

        # Callbacks preenchidos pelo controlador (main.py)
        self.on_carregar_ficheiro = None
        self.on_avancar = None
        self.on_retroceder = None
        self.on_editar_tarefa = None        # (id, dict) -> (ok, mensagem)
        self.on_adicionar_tarefa = None     # (linha) -> (ok, mensagem)
        self.on_trocar_algoritmo = None
        self.on_novo_sistema = None         # (algoritmo, quantum, cpus) -> (ok, mensagem)
        self.on_executar_tudo = None        # modo de execução completa (req. A.1.5b)
        self.on_alterar_cpus = None         # (n) -> (ok, mensagem)
        self.on_alternar_admissao = None    # (bool) -> None

        self.em_execucao = False
        self.delay_ms = 1
        self.ultimo_estado = None
        self._log_exibido = []           # entradas já escritas no painel de log (evita redesenhar tudo)
        self._setup_layout()

    # ------------------------------------------------------------------ layout
    def _setup_layout(self):
        barra = tk.Frame(self.root, bg="#f0f0f0", height=50)
        barra.pack(fill=tk.X, side=tk.TOP, padx=10, pady=5)
        self.frame_controles = barra

        def botao(texto, comando, cor="#e1e1e1", negrito=False, pai=barra, **pack):
            b = tk.Button(pai, text=texto, command=comando, bg=cor,
                          font=("Arial", 9, "bold" if negrito else "normal"))
            # dict(...) em vez de {"padx": 3} | pack: o operador | de dicionários só existe a
            # partir do Python 3.9 e quebrava a execução em interpretadores mais antigos (R0).
            b.pack(side=tk.LEFT, **dict({"padx": 3}, **pack))
            return b

        botao("📁 Abrir Ficheiro", self._acao_abrir_ficheiro, negrito=True)
        self.lbl_arquivo = tk.Label(barra, text="Ficheiro: (nenhum)", font=("Arial", 8, "italic"),
                                    bg="#f0f0f0", fg="#555555")
        self.lbl_arquivo.pack(side=tk.LEFT, padx=(2, 10))
        # "Novo sistema" permite montar a simulação inteira pela interface, sem arquivo (essencial
        # se o arquivo falhar na defesa; req. A.3.1 configuração "antes" da simulação).
        botao("🆕 Novo Sistema", self._abrir_janela_novo_sistema)
        botao("◄ Retroceder", self._acao_retroceder, padx=(10, 3))
        self.btn_play = botao("▶ Play", self.alternar_play_pausa, "#d4edda", True)
        botao("Avançar ►", self._acao_avancar)
        # Modo de execução completa (req. A.1.5b / A.1.5.3): roda até o fim sem intervenção e só
        # mostra o resultado final. O "Play" é outra coisa: anima o passo-a-passo.
        botao("⏩ Executar Tudo", self._acao_executar_tudo, "#cfe2ff", True)
        botao("➕ Nova Tarefa", self._abrir_janela_nova_tarefa, padx=10)
        botao("💾 Exportar SVG", self.acao_exportar_svg)

        # Segunda barra: parâmetros do SISTEMA alteráveis durante a simulação (req. A.3.1) e, à
        # direita, o status (relógio global etc.), que não cabia mais na primeira barra.
        config = tk.Frame(self.root, bg="#f0f0f0")
        config.pack(fill=tk.X, side=tk.TOP, padx=10, pady=(0, 5))
        self.lbl_status = tk.Label(config, text="Tick: 0 | Algo: - | CPUs: -",
                                   font=("Arial", 10, "bold"), bg="#f0f0f0")
        self.lbl_status.pack(side=tk.RIGHT, padx=10)
        tk.Label(config, text="Algoritmo:", bg="#f0f0f0", font=("Arial", 9)).pack(side=tk.LEFT, padx=(3, 2))
        self.cb_algoritmo = ttk.Combobox(config, values=list(ESCALONADORES), width=6, state="readonly")
        self.cb_algoritmo.pack(side=tk.LEFT, padx=3)
        self.cb_algoritmo.bind("<<ComboboxSelected>>", self._acao_trocar_algoritmo)
        tk.Label(config, text="CPUs:", bg="#f0f0f0", font=("Arial", 9)).pack(side=tk.LEFT, padx=(12, 2))
        self.sp_cpus = tk.Spinbox(config, from_=1, to=256, width=4)
        self.sp_cpus.pack(side=tk.LEFT)
        botao("Aplicar", self._acao_alterar_cpus, pai=config)
        self.var_admissao = tk.BooleanVar(value=True)
        tk.Checkbutton(config, text="Teste de escalonabilidade ativo (desmarque = modo diagnóstico)",
                       variable=self.var_admissao, command=self._acao_alternar_admissao,
                       bg="#f0f0f0", font=("Arial", 9)).pack(side=tk.LEFT, padx=(12, 3))

        corpo = tk.Frame(self.root, bg="white")
        corpo.pack(fill=tk.BOTH, expand=True, padx=10, pady=5)

        # Gantt com barras de rolagem
        frame_gantt = tk.Frame(corpo, bg="white")
        frame_gantt.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 5))
        scroll_x = ttk.Scrollbar(frame_gantt, orient=tk.HORIZONTAL)
        scroll_y = ttk.Scrollbar(frame_gantt, orient=tk.VERTICAL)
        self.canvas_gantt = tk.Canvas(frame_gantt, bg="white", xscrollcommand=scroll_x.set,
                                      yscrollcommand=scroll_y.set)
        scroll_x.config(command=self.canvas_gantt.xview)
        scroll_y.config(command=self.canvas_gantt.yview)
        scroll_x.pack(side=tk.BOTTOM, fill=tk.X)
        scroll_y.pack(side=tk.RIGHT, fill=tk.Y)
        self.canvas_gantt.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # Painel lateral: depurador + legenda
        lateral = tk.LabelFrame(corpo, text="Depurador & Legenda", bg="#f9f9f9", width=250)
        lateral.pack(side=tk.RIGHT, fill=tk.Y, padx=(5, 0))
        lateral.pack_propagate(False)

        def secao(titulo, altura_linhas):
            tk.Label(lateral, text=titulo, font=("Arial", 9, "bold"), bg="#f9f9f9").pack(
                anchor="w", padx=5, pady=(5, 1))
            lbl = tk.Label(lateral, text="", font=("Consolas", 8), bg="#ffffff", relief="sunken",
                           anchor="nw", justify="left", wraplength=230, height=altura_linhas)
            lbl.pack(padx=5, pady=1, fill=tk.X)
            return lbl

        self.txt_prontos = secao("📌 Fila de Prontos", 2)
        self.txt_aperiodicas = secao("📥 Fila de Aperiódicas", 2)
        self.txt_cpus_estado = secao("💻 Estado das CPUs", 3)
        self.txt_servidores = secao("🛎 Servidores", 4)

        ttk.Separator(lateral, orient="horizontal").pack(fill=tk.X, padx=5, pady=4)
        prims, alt = construir_legenda(6, 4, 1, alt_item=19)   # item compacto: a legenda cresceu
        canvas_leg = tk.Canvas(lateral, bg="#f9f9f9", highlightthickness=0, height=alt, width=240)
        canvas_leg.pack(padx=2, pady=2)
        desenhar_no_canvas(canvas_leg, prims)

        # Parte de baixo: TCB (esquerda) e log da simulação (direita), visíveis ao mesmo tempo
        base = tk.Frame(self.root)
        base.pack(fill=tk.X, side=tk.BOTTOM, padx=10, pady=5)

        frame_tcb = tk.LabelFrame(base, text="Bloco de Controle de Tarefas (TCB) — duplo clique para editar",
                                  height=170)
        frame_tcb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 5))
        frame_tcb.pack_propagate(False)
        colunas = ("ID", "Tipo", "Ingresso", "Duração", "Restante", "Período", "Deadline",
                   "Concluídas", "Misses", "CPU", "Estado")
        self.tabela_tcb = ttk.Treeview(frame_tcb, columns=colunas, show="headings", height=5)
        # Larguras ajustadas ao conteúdo (a tabela divide a largura da janela com o painel de log)
        larguras = {"ID": 45, "Tipo": 85, "Ingresso": 68, "Duração": 66, "Restante": 70, "Período": 64,
                    "Deadline": 68, "Concluídas": 84, "Misses": 52, "CPU": 38, "Estado": 118}
        for col in colunas:
            self.tabela_tcb.heading(col, text=col)
            self.tabela_tcb.column(col, anchor="center", width=larguras[col], stretch=False)
        self.tabela_tcb.tag_configure("rejeitada", foreground="#999999")
        sb = ttk.Scrollbar(frame_tcb, orient=tk.VERTICAL, command=self.tabela_tcb.yview)
        self.tabela_tcb.configure(yscrollcommand=sb.set)
        self.tabela_tcb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tabela_tcb.bind("<Double-1>", self._on_double_click_tcb)

        frame_log = tk.LabelFrame(base, text="Log da simulação (admissão, rejeições, edições)",
                                  height=170, width=430)
        frame_log.pack(side=tk.RIGHT, fill=tk.Y)
        frame_log.pack_propagate(False)
        self.txt_log = tk.Text(frame_log, wrap="word", font=("Consolas", 8), state="disabled", height=8)
        sb_log = ttk.Scrollbar(frame_log, orient=tk.VERTICAL, command=self.txt_log.yview)
        self.txt_log.configure(yscrollcommand=sb_log.set)
        sb_log.pack(side=tk.RIGHT, fill=tk.Y)
        self.txt_log.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        # Cores por nível: a rejeição precisa saltar aos olhos entre as linhas informativas
        self.txt_log.tag_configure("ERRO", foreground="#b00020", font=("Consolas", 8, "bold"))
        self.txt_log.tag_configure("AVISO", foreground="#b26a00")
        self.txt_log.tag_configure("INFO", foreground="#444444")

    # ------------------------------------------------------------------ ações
    def _acao_abrir_ficheiro(self):
        # "Todos os ficheiros" PRIMEIRO: o arquivo de configuração pode ter qualquer nome, inclusive
        # sem extensão (req. A.3.3.4); com o filtro *.txt como padrão ele nem apareceria na lista.
        caminho = filedialog.askopenfilename(
            title="Selecionar Ficheiro de Configuração",
            filetypes=[("Todos os Ficheiros", "*"), ("Ficheiros de Texto", "*.txt")])
        if caminho and callable(self.on_carregar_ficheiro):
            self.pausar_animacao()
            if self.on_carregar_ficheiro(caminho):     # só troca o rótulo se carregou de fato
                self.lbl_arquivo.config(text=f"Ficheiro: {os.path.basename(caminho)}", fg="#0066cc")

    def _acao_avancar(self):
        """Botão Avançar: pede ao controlador um tick a mais (modo passo a passo, req. A.1.5a)."""
        if callable(self.on_avancar):
            self.on_avancar()

    def _acao_retroceder(self):
        """Botão Retroceder: pede ao controlador para voltar um tick, usando o histórico de
        snapshots (req. A.1.5.2)."""
        if callable(self.on_retroceder):
            self.on_retroceder()

    def _acao_trocar_algoritmo(self, event=None):
        """Combobox de algoritmo: troca RM/EDF durante a simulação (req. A.3.1). A troca e o aviso
        de escalonabilidade são decididos pelo simulador."""
        if callable(self.on_trocar_algoritmo):
            self.on_trocar_algoritmo(self.cb_algoritmo.get())

    def _acao_executar_tudo(self):
        """Botão Executar Tudo (req. A.1.5b). A animação é pausada antes, para os dois modos de
        execução não avançarem ao mesmo tempo."""
        self.pausar_animacao()
        if callable(self.on_executar_tudo):
            self.on_executar_tudo()

    def _acao_alterar_cpus(self):
        """Botão Aplicar das CPUs: muda a quantidade de processadores durante a simulação (req. G2
        e A.3.1). O simulador valida o valor; aqui só se mostra o resultado (aviso se aceito,
        erro com o motivo se recusado)."""
        if callable(self.on_alterar_cpus):
            ok, msg = self.on_alterar_cpus(self.sp_cpus.get())
            (self.criar_mensagem_aviso if ok else self.criar_mensagem_erro)(msg)

    def _acao_alternar_admissao(self):
        """Checkbox do teste de escalonabilidade. Desmarcada, liga o modo diagnóstico: tarefas
        reprovadas entram SEM GARANTIA, para se poder demonstrar a perda de prazo (cenário 15)."""
        if callable(self.on_alternar_admissao):
            self.on_alternar_admissao(bool(self.var_admissao.get()))

    def alternar_play_pausa(self):
        """Botão Play/Pausa: alterna a animação automática tick a tick, mudando o texto e a cor do
        botão para indicar o estado atual."""
        self.em_execucao = not self.em_execucao
        if self.em_execucao:
            self.btn_play.config(text="⏸ Pausa", bg="#f8d7da")
            self._loop_animacao()
        else:
            self.btn_play.config(text="▶ Play", bg="#d4edda")

    def pausar_animacao(self):
        self.em_execucao = False
        self.btn_play.config(text="▶ Play", bg="#d4edda")

    def _loop_animacao(self):
        """Passo da animação: avança um tick e se reagenda com root.after. Usa after (e não um laço
        com sleep) para a janela continuar respondendo enquanto anima."""
        if self.em_execucao:
            self._acao_avancar()
            if self.em_execucao:
                self.root.after(self.delay_ms, self._loop_animacao)

    # --------------------------------------------------------------- renderização
    def renderizar_estado(self, estado):
        self.ultimo_estado = estado
        rejeitadas = sum(1 for t in estado.tarefas.values() if t.estado == "REJEITADA")
        extra = f" | Rejeitadas: {rejeitadas}" if rejeitadas else ""
        self.lbl_status.config(text=f"Tick: {estado.tick} | Algo: {estado.algoritmo} | "
                                    f"Quantum: {estado.quantum} | CPUs: {estado.cpus}{extra}")
        self.cb_algoritmo.set(estado.algoritmo)
        self.sp_cpus.delete(0, tk.END)
        self.sp_cpus.insert(0, str(estado.cpus))
        self.var_admissao.set(estado.admissao_ativa)
        self.atualizar_log(estado)
        self.atualizar_tabela_tcb(estado)
        self.atualizar_painel_lateral(estado)
        self.desenhar_gantt(estado)
        self.root.update_idletasks()

    def atualizar_log(self, estado):
        """
        Mostra no painel o log que o estado traz. Como o log faz parte do histórico, ao
        retroceder ele encolhe: nesse caso o painel é reescrito; no avanço normal só se acrescenta.
        """
        novo = list(estado.log)
        if novo == self._log_exibido:
            return
        self.txt_log.config(state="normal")
        if novo[:len(self._log_exibido)] != self._log_exibido:      # retrocedeu: refaz do zero
            self.txt_log.delete("1.0", tk.END)
            self._log_exibido = []
        for tick, nivel, texto in novo[len(self._log_exibido):]:
            self.txt_log.insert(tk.END, f"[t={tick}] {nivel}: {texto}\n", nivel)
        self._log_exibido = novo
        self.txt_log.config(state="disabled")
        self.txt_log.see(tk.END)

    def atualizar_tabela_tcb(self, estado):
        """Reconstrói a tabela de TCBs (req. A.1.5.1: examinar cada tarefa). Servidores mostram a
        capacidade em vez do tempo restante, porque é isso que importa num servidor. O BS não
        tem capacidade."""
        for item in self.tabela_tcb.get_children():
            self.tabela_tcb.delete(item)
        for tid in sorted(estado.tarefas, key=chave_ordenacao_id):
            t = estado.tarefas[tid]
            if t.eh_servidor() and t.tipo != "SERVIDOR_BS":
                restante = f"cap {t.capacidade_atual}/{t.duracao}"      # servidores mostram a capacidade
            elif t.eh_servidor():
                restante = "-"
            else:
                restante = max(0, t.duracao - t.tempo_executado)
            if t.estado in ("NOVA", "REJEITADA") or t.eh_servidor():
                deadline = "-"
            else:
                deadline = "∞" if t.deadline_absoluto == SEM_PRAZO else t.deadline_absoluto
            misses = sum(1 for ev in t.historico_eventos if ev.tipo == "DEADLINE_MISS")
            cpu = f"C{t.cpu_atual}" if t.cpu_atual is not None else "-"
            self.tabela_tcb.insert("", tk.END, iid=tid, tags=("rejeitada",) if t.estado == "REJEITADA" else (),
                                   values=(rotulo_tarefa(tid), NOMES_TIPO.get(t.tipo, t.tipo), t.ingresso,
                                           t.duracao, restante, t.periodo, deadline,
                                           t.execucoes_concluidas, misses, cpu, t.estado))

    def atualizar_painel_lateral(self, estado):
        """Atualiza o painel lateral: fila global de prontas, fila global de aperiódicas, estado de
        cada CPU (inclusive tempo desligada e CPUs removidas, req. A.1.2) e capacidade dos
        servidores."""
        fmt = lambda ids: ", ".join(rotulo_tarefa(i) for i in ids) if ids else "(vazia)"
        self.txt_prontos.config(text=fmt(estado.fila_prontos))
        self.txt_aperiodicas.config(text=fmt(estado.fila_aperiodicas))
        linhas = []
        for c in estado.cpus_estado:
            if c.get("removida_em") is not None:
                linhas.append(f"C{c['id']}: removida em t={c['removida_em']} (off {c['tempo_desligado']})")
                continue
            acao = f"executando {rotulo_tarefa(c['tarefa_atual'])}" if c["tarefa_atual"] else "ociosa/desligada"
            linhas.append(f"C{c['id']}: {acao} (off {c['tempo_desligado']})")
        self.txt_cpus_estado.config(text="\n".join(linhas) or "N/A")
        srv = []
        for s in estado.servidores:
            cap = "" if s["tipo"] == "SERVIDOR_BS" else f" cap {s['capacidade']}/{s['maximo']}"
            alvo = f" → {rotulo_tarefa(s['servindo'])}" if s["servindo"] else ""
            srv.append(f"{rotulo_tarefa(s['id'])} [{s['estado'][:4]}]{cap}{alvo}")
        self.txt_servidores.config(text="\n".join(srv) or "(nenhum)")

    def desenhar_gantt(self, estado):
        # O gráfico é redesenhado inteiro a cada passo: é simples, fica sempre consistente com o
        # estado (inclusive ao retroceder/editar) e, para o tamanho das simulações, é rápido.
        prims, largura, altura, x_atual = construir_gantt(estado.tarefas, estado.cpus_estado, estado.tick)
        self.canvas_gantt.delete("all")
        desenhar_no_canvas(self.canvas_gantt, prims)
        self.canvas_gantt.config(scrollregion=(0, 0, largura, altura))
        # Mantém o tick atual visível enquanto a simulação avança
        self.canvas_gantt.update_idletasks()
        vw = max(self.canvas_gantt.winfo_width(), 1)
        self.canvas_gantt.xview_moveto(max(0, (x_atual - vw + 120) / largura) if x_atual > vw - 80 else 0)

    # ----------------------------------------------------------------- diálogos
    def _on_double_click_tcb(self, event):
        tid = self.tabela_tcb.identify_row(event.y)
        if tid and self.ultimo_estado and tid in self.ultimo_estado.tarefas:
            self._abrir_janela_edicao_tarefa(tid)

    def _abrir_janela_edicao_tarefa(self, tid):
        """
        Edição de QUALQUER característica da tarefa no passo atual (req. A.1.5.2 e A.3.4).
        O formulário já vem preenchido com os valores atuais (valores padrão, req. A.3.2); o
        motor decide o que pode mudar e, se recusar, a janela fica aberta com o motivo.
        """
        t = self.ultimo_estado.tarefas[tid]
        top = tk.Toplevel(self.root)
        top.title(f"Editar Tarefa - {rotulo_tarefa(tid)}")
        top.resizable(False, False)
        tk.Label(top, text=f"Alterar parâmetros de {rotulo_tarefa(tid)} ({NOMES_TIPO.get(t.tipo, t.tipo)})",
                 font=("Arial", 10, "bold")).pack(pady=5)
        if t.estado == "REJEITADA":
            tk.Label(top, text=f"Rejeitada: {t.motivo_rejeicao}", wraplength=360, fg="#8b0000").pack(padx=8)
        form = tk.Frame(top)
        form.pack(pady=5, padx=10)

        def campo(linha, rotulo, valor):
            """Cria um par rótulo + campo de texto já preenchido com o valor atual da tarefa, para
            o usuário só mudar o que quiser."""
            tk.Label(form, text=rotulo).grid(row=linha, column=0, sticky="e", pady=2)
            ent = tk.Entry(form, width=12)
            ent.insert(0, valor)
            ent.grid(row=linha, column=1, pady=2, sticky="w")
            return ent

        ent_dur = campo(0, "Capacidade:" if t.eh_servidor() else "Duração:", str(t.duracao))
        ent_dl = campo(1, "Prazo (deadline):", "" if t.prazo == SEM_PRAZO else str(t.prazo))
        ent_per = campo(2, "Período:", str(t.periodo))
        ent_ing = campo(3, "Ingresso:", str(t.ingresso))
        ent_cor = campo(4, "Cor (RRGGBB):", str(t.cor))
        tk.Label(form, text="Estado:").grid(row=5, column=0, sticky="e", pady=2)
        cb = ttk.Combobox(form, values=ESTADOS_EDITAVEIS, width=12, state="readonly")
        cb.set(t.estado)
        cb.grid(row=5, column=1, pady=2, sticky="w")
        tk.Label(top, text="Período: >0 periódica/servidor, 0 aperiódica, <0 esporádica (não muda o tipo).\n"
                           "Ingresso: só antes de a tarefa entrar no sistema (estado NOVA).",
                 font=("Arial", 8), fg="#555555", justify="left").pack(padx=8)

        def salvar():
            """Converte os campos e envia a edição ao controlador. Valores não numéricos são
            barrados aqui com mensagem clara. A validação semântica (tipo, escalonabilidade)
            fica no simulador, que pode recusar e explicar o motivo (req. A.3.4)."""
            try:
                dados = {"duracao": int(ent_dur.get()), "periodo": int(ent_per.get()),
                         "ingresso": int(ent_ing.get()), "cor": ent_cor.get().strip(),
                         "estado": cb.get()}
                if ent_dl.get().strip():
                    dados["prazo"] = int(ent_dl.get())
            except ValueError:
                self.criar_mensagem_erro("Duração, prazo, período e ingresso devem ser números inteiros.")
                return
            ok, msg = self.on_editar_tarefa(tid, dados) if self.on_editar_tarefa else (False, "Sem controlador.")
            if ok:
                top.destroy()
                self.criar_mensagem_aviso(msg)
            else:
                self.criar_mensagem_erro(msg)        # a janela fica aberta para corrigir

        tk.Button(top, text="Salvar Alterações", command=salvar, bg="#d1ecf1").pack(pady=10)

    def _linha_modelo(self):
        """
        Linha-modelo para a janela "Nova Tarefa" (valores padrão sugeridos, req. A.3.2): primeiro
        id livre T<n>, próxima cor da paleta, ingresso no tick atual, C=1, T=10, D=10.
        """
        estado = self.ultimo_estado
        usados = {i.upper() for i in estado.tarefas} if estado else set()
        n = 1
        while f"T{n}" in usados or str(n) in usados:
            n += 1
        cor = PALETA_PADRAO[len(usados) % len(PALETA_PADRAO)]
        tick = estado.tick if estado else 0
        return f"T{n};{cor};{tick};1;10;10"

    def _abrir_janela_nova_tarefa(self):
        """Janela de nova tarefa: usa o mesmo formato de linha do arquivo, para que as regras de
        validação sejam exatamente as do leitor. A entrada já vem com uma linha-modelo (valores
        padrão, req. A.3.2)."""
        top = tk.Toplevel(self.root)
        top.title("Nova Tarefa")
        top.geometry("600x230")
        tk.Label(top, text="Digite a tarefa no mesmo formato do arquivo de configuração:",
                 font=("Arial", 9, "bold")).pack(pady=(8, 2))
        tk.Label(top, text="id;cor;ingresso;duracao;periodo;prazo;lista_eventos\n"
                           "periódica: T5;E53935;0;2;10;10      aperiódica: A2;00AA00;12;2;0;30\n"
                           "esporádica: E2;3949AB;0;1;-7;14;0,7,14   servidores: BSxx, PSxx, DSxx, SSxx",
                 font=("Consolas", 9), justify="left").pack()
        ent = tk.Entry(top, width=76)
        ent.insert(0, self._linha_modelo())          # valores padrão já preenchidos (req. A.3.2)
        ent.pack(pady=8, padx=10)
        tk.Label(top, text="Se o ingresso for o tick atual, o teste de escalonabilidade roda agora e "
                           "pode barrar a inserção.", font=("Arial", 8), fg="#555555").pack()

        def criar():
            """Envia a linha ao controlador. Se aceita, fecha a janela. Se recusada (formato ou
            escalonabilidade), mantém a janela aberta com o texto, para o usuário corrigir."""
            ok, msg = self.on_adicionar_tarefa(ent.get()) if self.on_adicionar_tarefa else (False, "Sem controlador.")
            if ok:
                top.destroy()
                self.criar_mensagem_aviso(msg)
            else:
                self.criar_mensagem_erro(msg)

        tk.Button(top, text="Criar tarefa", command=criar, bg="#d1ecf1").pack(pady=4)

    def _abrir_janela_novo_sistema(self):
        """Cria um sistema vazio pela interface, com valores padrão sugeridos (req. A.3.2)."""
        top = tk.Toplevel(self.root)
        top.title("Novo Sistema")
        top.resizable(False, False)
        tk.Label(top, text="Parâmetros do sistema (1ª linha do arquivo de configuração)",
                 font=("Arial", 10, "bold")).pack(pady=6, padx=10)
        form = tk.Frame(top)
        form.pack(padx=10)
        tk.Label(form, text="Algoritmo:").grid(row=0, column=0, sticky="e", pady=2)
        cb = ttk.Combobox(form, values=list(ESCALONADORES), width=8, state="readonly")
        cb.set(ALGORITMO_PADRAO)
        cb.grid(row=0, column=1, sticky="w")
        tk.Label(form, text="Quantum:").grid(row=1, column=0, sticky="e", pady=2)
        ent_q = tk.Entry(form, width=8)
        ent_q.insert(0, str(QUANTUM_PADRAO))
        ent_q.grid(row=1, column=1, sticky="w")
        tk.Label(form, text="Qtde. de CPUs:").grid(row=2, column=0, sticky="e", pady=2)
        sp = tk.Spinbox(form, from_=1, to=256, width=6)
        sp.delete(0, tk.END)
        sp.insert(0, str(CPUS_PADRAO))
        sp.grid(row=2, column=1, sticky="w")
        tk.Label(top, text="Depois use \"Nova Tarefa\" para incluir tarefas e servidores.",
                 font=("Arial", 8), fg="#555555").pack(pady=4)

        def criar():
            """Cria um sistema vazio com algoritmo, quantum e CPUs escolhidos. Permite montar tudo
            na interface sem arquivo, caso o arquivo falhe na defesa."""
            ok, msg = (self.on_novo_sistema(cb.get(), ent_q.get(), sp.get())
                       if self.on_novo_sistema else (False, "Sem controlador."))
            if ok:
                top.destroy()
                self.pausar_animacao()
                self.lbl_arquivo.config(text="Ficheiro: (sistema criado na interface)", fg="#0066cc")
            else:
                self.criar_mensagem_erro(msg)

        tk.Button(top, text="Criar sistema", command=criar, bg="#d1ecf1").pack(pady=8)

    # ---------------------------------------------------------------- exportação
    def _montar_svg(self):
        # Usa construir_gantt (e não uma captura da janela) para o arquivo cobrir TODA a
        # simulação, sem limite de tempo e sem depender do que está visível (req. A.2.4).
        e = self.ultimo_estado
        prims, largura, altura, _ = construir_gantt(e.tarefas, e.cpus_estado, e.tick)
        # Legenda ao final, em 3 colunas
        leg, alt_leg = construir_legenda(20, altura, colunas=3)
        return gerar_svg(prims + leg, max(largura, 700), altura + alt_leg + 10)

    def exportar_svg_automatico(self, caminho):
        """Grava o SVG sem perguntar. Devolve False se não conseguiu (pasta sem permissão etc.)."""
        if not self.ultimo_estado:
            return False
        try:
            with open(caminho, "w", encoding="utf-8") as f:
                f.write(self._montar_svg())
        except OSError as erro:
            self.criar_mensagem_aviso(f"Não foi possível gravar '{caminho}': {erro}")
            return False
        self.criar_mensagem_aviso(f"Gráfico de Gantt completo exportado em:\n{caminho}")
        return True

    def acao_exportar_svg(self):
        """Exportação manual do Gantt em SVG, em qualquer momento. O SVG é gerado das primitivas de
        desenho, não de um print da tela (req. A.2.4)."""
        if not self.ultimo_estado:
            self.criar_mensagem_erro("Não há dados de simulação para exportar!")
            return
        caminho = filedialog.asksaveasfilename(title="Salvar Gráfico de Gantt como SVG",
                                               defaultextension=".svg", filetypes=[("Arquivo SVG", "*.svg")])
        if caminho:
            self.exportar_svg_automatico(caminho)

    # ----------------------------------------------------------------- mensagens
    def criar_mensagem_erro(self, mensagem):
        print(f"[ERRO] {mensagem}")
        messagebox.showerror("Erro do Sistema", mensagem, parent=self.root)

    def criar_mensagem_aviso(self, mensagem):
        """Mostra um aviso em janela e repete no terminal, para ficar registrado mesmo se a janela
        for fechada."""
        print(f"[AVISO] {mensagem}")
        messagebox.showwarning("Aviso do Sistema", mensagem, parent=self.root)

    def iniciar_loop(self):
        """Entrega o controle ao laço de eventos do Tk. Só retorna quando a janela é fechada."""
        self.root.mainloop()
