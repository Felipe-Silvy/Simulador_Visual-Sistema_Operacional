import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from escalonador import ESCALONADORES
from gantt_render import (construir_gantt, construir_legenda, desenhar_no_canvas,
                          gerar_svg, rotulo_tarefa)
from tcb import SEM_PRAZO, chave_ordenacao_id

NOMES_TIPO = {"PERIODICA": "Periódica", "APERIODICA": "Aperiódica", "ESPORADICA": "Esporádica",
              "SERVIDOR_BS": "Servidor BS", "SERVIDOR_PS": "Servidor PS",
              "SERVIDOR_DS": "Servidor DS", "SERVIDOR_SS": "Servidor SS"}
ESTADOS_EDITAVEIS = ["AGUARDANDO", "PRONTA", "EXECUTANDO", "SUSPENSA", "TERMINADA", "NOVA", "REJEITADA"]


class GerenciadorGrafico:
    """
    Interface Tkinter: Gantt, tabela TCB, painel do depurador e controle da simulação.
    Não contém lógica de simulação: tudo chega por callbacks ligados no main.py.
    """

    def __init__(self, titulo="Simulador de SO - Dashboard", largura=1280, altura=820):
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

        self.em_execucao = False
        self.delay_ms = 1
        self.ultimo_estado = None
        self._setup_layout()

    # ------------------------------------------------------------------ layout
    def _setup_layout(self):
        barra = tk.Frame(self.root, bg="#f0f0f0", height=50)
        barra.pack(fill=tk.X, side=tk.TOP, padx=10, pady=5)
        self.frame_controles = barra

        def botao(texto, comando, cor="#e1e1e1", negrito=False, **pack):
            b = tk.Button(barra, text=texto, command=comando, bg=cor,
                          font=("Arial", 9, "bold" if negrito else "normal"))
            b.pack(side=tk.LEFT, **({"padx": 3} | pack))
            return b

        botao("📁 Abrir Ficheiro", self._acao_abrir_ficheiro, negrito=True)
        self.lbl_arquivo = tk.Label(barra, text="Ficheiro: (nenhum)", font=("Arial", 8, "italic"),
                                    bg="#f0f0f0", fg="#555555")
        self.lbl_arquivo.pack(side=tk.LEFT, padx=(2, 10))
        botao("◄ Retroceder", self._acao_retroceder)
        self.btn_play = botao("▶ Play", self.alternar_play_pausa, "#d4edda", True)
        botao("Avançar ►", self._acao_avancar)
        botao("➕ Nova Tarefa", self._abrir_janela_nova_tarefa, padx=10)
        botao("💾 Exportar SVG", self.acao_exportar_svg)

        self.cb_algoritmo = ttk.Combobox(barra, values=list(ESCALONADORES), width=6, state="readonly")
        self.cb_algoritmo.pack(side=tk.LEFT, padx=3)
        self.cb_algoritmo.bind("<<ComboboxSelected>>", self._acao_trocar_algoritmo)

        self.lbl_status = tk.Label(barra, text="Tick: 0 | Algo: - | CPUs: -",
                                   font=("Arial", 10, "bold"), bg="#f0f0f0")
        self.lbl_status.pack(side=tk.RIGHT, padx=10)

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
        prims, alt = construir_legenda(6, 4, 1)
        canvas_leg = tk.Canvas(lateral, bg="#f9f9f9", highlightthickness=0, height=alt, width=240)
        canvas_leg.pack(padx=2, pady=2)
        desenhar_no_canvas(canvas_leg, prims)

        # Tabela TCB
        frame_tcb = tk.LabelFrame(self.root, text="Bloco de Controle de Tarefas (TCB) — duplo clique para editar",
                                  height=170)
        frame_tcb.pack(fill=tk.X, side=tk.BOTTOM, padx=10, pady=5)
        frame_tcb.pack_propagate(False)
        colunas = ("ID", "Tipo", "Ingresso", "Duração", "Restante", "Período", "Deadline",
                   "Concluídas", "Misses", "CPU", "Estado")
        self.tabela_tcb = ttk.Treeview(frame_tcb, columns=colunas, show="headings", height=5)
        for col in colunas:
            self.tabela_tcb.heading(col, text=col)
            self.tabela_tcb.column(col, anchor="center", width=95 if col in ("Tipo", "Estado") else 70)
        self.tabela_tcb.tag_configure("rejeitada", foreground="#999999")
        sb = ttk.Scrollbar(frame_tcb, orient=tk.VERTICAL, command=self.tabela_tcb.yview)
        self.tabela_tcb.configure(yscrollcommand=sb.set)
        self.tabela_tcb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tabela_tcb.bind("<Double-1>", self._on_double_click_tcb)

    # ------------------------------------------------------------------ ações
    def _acao_abrir_ficheiro(self):
        caminho = filedialog.askopenfilename(
            title="Selecionar Ficheiro de Configuração",
            filetypes=[("Ficheiros de Texto", "*.txt"), ("Todos os Ficheiros", "*.*")])
        if caminho and callable(self.on_carregar_ficheiro):
            self.lbl_arquivo.config(text=f"Ficheiro: {os.path.basename(caminho)}", fg="#0066cc")
            self.pausar_animacao()
            self.on_carregar_ficheiro(caminho)

    def _acao_avancar(self):
        if callable(self.on_avancar):
            self.on_avancar()

    def _acao_retroceder(self):
        if callable(self.on_retroceder):
            self.on_retroceder()

    def _acao_trocar_algoritmo(self, event=None):
        if callable(self.on_trocar_algoritmo):
            self.on_trocar_algoritmo(self.cb_algoritmo.get())

    def alternar_play_pausa(self):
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
        if self.em_execucao:
            self._acao_avancar()
            if self.em_execucao:
                self.root.after(self.delay_ms, self._loop_animacao)

    # --------------------------------------------------------------- renderização
    def renderizar_estado(self, estado):
        self.ultimo_estado = estado
        self.lbl_status.config(text=f"Tick: {estado.tick} | Algo: {estado.algoritmo} | CPUs: {estado.cpus}")
        self.cb_algoritmo.set(estado.algoritmo)
        self.atualizar_tabela_tcb(estado)
        self.atualizar_painel_lateral(estado)
        self.desenhar_gantt(estado)
        self.root.update_idletasks()

    def atualizar_tabela_tcb(self, estado):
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
        fmt = lambda ids: ", ".join(rotulo_tarefa(i) for i in ids) if ids else "(vazia)"
        self.txt_prontos.config(text=fmt(estado.fila_prontos))
        self.txt_aperiodicas.config(text=fmt(estado.fila_aperiodicas))
        linhas = []
        for c in estado.cpus_estado:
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
        t = self.ultimo_estado.tarefas[tid]
        top = tk.Toplevel(self.root)
        top.title(f"Editar Tarefa - {rotulo_tarefa(tid)}")
        top.geometry("340x250")
        top.resizable(False, False)
        tk.Label(top, text=f"Alterar parâmetros de {rotulo_tarefa(tid)} ({NOMES_TIPO.get(t.tipo, t.tipo)})",
                 font=("Arial", 10, "bold")).pack(pady=5)
        if t.estado == "REJEITADA":
            tk.Label(top, text=f"Rejeitada: {t.motivo_rejeicao}", wraplength=320, fg="#8b0000").pack(padx=8)
        form = tk.Frame(top)
        form.pack(pady=5, padx=10)
        rotulo_dur = "Capacidade:" if t.eh_servidor() else "Duração:"
        tk.Label(form, text=rotulo_dur).grid(row=0, column=0, sticky="e", pady=2)
        ent_dur = tk.Entry(form, width=10)
        ent_dur.insert(0, str(t.duracao))
        ent_dur.grid(row=0, column=1, pady=2)
        tk.Label(form, text="Prazo (deadline):").grid(row=1, column=0, sticky="e", pady=2)
        ent_dl = tk.Entry(form, width=10)
        ent_dl.insert(0, "" if t.prazo == SEM_PRAZO else str(t.prazo))
        ent_dl.grid(row=1, column=1, pady=2)
        tk.Label(form, text="Estado:").grid(row=2, column=0, sticky="e", pady=2)
        cb = ttk.Combobox(form, values=ESTADOS_EDITAVEIS, width=12, state="readonly")
        cb.set(t.estado)
        cb.grid(row=2, column=1, pady=2)

        def salvar():
            try:
                dados = {"duracao": int(ent_dur.get()), "estado": cb.get()}
                if ent_dl.get().strip():
                    dados["prazo"] = int(ent_dl.get())
            except ValueError:
                self.criar_mensagem_erro("Por favor, insira números inteiros válidos!")
                return
            ok, msg = self.on_editar_tarefa(tid, dados) if self.on_editar_tarefa else (False, "Sem controlador.")
            if ok:
                top.destroy()
                self.criar_mensagem_aviso(msg)
            else:
                self.criar_mensagem_erro(msg)        # a janela fica aberta para corrigir

        tk.Button(top, text="Salvar Alterações", command=salvar, bg="#d1ecf1").pack(pady=10)

    def _abrir_janela_nova_tarefa(self):
        top = tk.Toplevel(self.root)
        top.title("Nova Tarefa")
        top.geometry("560x190")
        tk.Label(top, text="Digite a tarefa no mesmo formato do arquivo de configuração:",
                 font=("Arial", 9, "bold")).pack(pady=(8, 2))
        tk.Label(top, text="id;cor;ingresso;duracao;periodo;prazo;lista_eventos\n"
                           "ex.: A2;00AA00;12;2;0;30     (servidores: BSxx, PSxx, DSxx, SSxx)",
                 font=("Consolas", 9), justify="left").pack()
        ent = tk.Entry(top, width=70)
        ent.pack(pady=8, padx=10)

        def criar():
            ok, msg = self.on_adicionar_tarefa(ent.get()) if self.on_adicionar_tarefa else (False, "Sem controlador.")
            if ok:
                top.destroy()
                self.criar_mensagem_aviso(msg)
            else:
                self.criar_mensagem_erro(msg)

        tk.Button(top, text="Criar tarefa", command=criar, bg="#d1ecf1").pack()

    # ---------------------------------------------------------------- exportação
    def _montar_svg(self):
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
        print(f"[AVISO] {mensagem}")
        messagebox.showwarning("Aviso do Sistema", mensagem, parent=self.root)

    def iniciar_loop(self):
        self.root.mainloop()
