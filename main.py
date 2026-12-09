import os

from GerenciadorGrafico import GerenciadorGrafico
from escalonador import ESCALONADORES, carregar_plugins
from leitor import LeitorConfiguracao
from simulador import Simulador


class EstadoGUI:
    """Fotografia do simulador no formato que a interface sabe desenhar."""

    def __init__(self, sim):
        self.tick = sim.relogio
        self.algoritmo = sim.nome_escalonador
        self.cpus = len(sim.processadores)
        self.tarefas = {str(t.id): t for t in sim.tarefas}       # id -> TCB
        self.fila_prontos = [str(t.id) for t in sim.fila_prontos]
        self.fila_aperiodicas = [str(t.id) for t in sim.fila_aperiodicas]
        self.cpus_estado = [{
            "id": c.id,
            "tarefa_atual": str(c.tarefa_atual.id) if c.tarefa_atual else None,
            "tempo_desligado": c.tempo_desligado_acumulado,
            "ticks_desligada": set(c.ticks_desligada),
        } for c in sim.processadores]
        self.servidores = [{
            "id": str(s.id), "tipo": s.tipo, "capacidade": s.capacidade_atual, "maximo": s.duracao,
            "servindo": str(s.tarefa_servida.id) if s.tarefa_servida else None, "estado": s.estado,
        } for s in sim.tarefas if s.eh_servidor()]


def main():
    # Plugins de escalonamento (pasta 'escalonadores/') precisam ser carregados antes da GUI
    _, erros_plugins = carregar_plugins()

    gui = GerenciadorGrafico(titulo="Simulador SO - Visualizador", largura=1280, altura=820)
    ctx = {"sim": None, "caminho": None, "final_notificado": False}

    if erros_plugins:
        gui.criar_mensagem_aviso("Plugins de escalonamento com erro:\n" + "\n".join(erros_plugins))

    def mostrar_mensagens(sim):
        # Rejeições/avisos de admissão gerados pelo último tick
        msgs = sim.coletar_mensagens()
        if msgs:
            gui.pausar_animacao()
            gui.criar_mensagem_aviso("\n".join(msgs))

    def carregar_arquivo_handler(caminho):
        leitor = LeitorConfiguracao()
        leitor.ler(caminho)
        if leitor.erros:
            gui.criar_mensagem_erro("Erros no arquivo de configuração:\n" + "\n".join(leitor.erros))
            return
        if leitor.avisos:
            gui.criar_mensagem_aviso("Avisos:\n" + "\n".join(leitor.avisos))
        ctx["sim"] = Simulador(leitor.num_cpus, leitor.tarefas, ESCALONADORES[leitor.escalonador]())
        ctx["caminho"] = caminho
        ctx["final_notificado"] = False
        gui.renderizar_estado(EstadoGUI(ctx["sim"]))

    def avancar_handler():
        sim = ctx["sim"]
        if not sim:
            gui.pausar_animacao()
            gui.criar_mensagem_aviso("Abra um arquivo de configuração primeiro.")
            return
        if sim.avancar():
            gui.renderizar_estado(EstadoGUI(sim))
            mostrar_mensagens(sim)
            return
        # Fim da simulação: mostra o estado final e gera a imagem do Gantt (req. A.2.4)
        gui.pausar_animacao()
        gui.renderizar_estado(EstadoGUI(sim))
        if ctx["final_notificado"]:
            return
        ctx["final_notificado"] = True
        destino = os.path.splitext(ctx["caminho"])[0] + "_gantt.svg"
        if not gui.exportar_svg_automatico(destino):
            gui.acao_exportar_svg()           # pasta sem permissão de escrita: deixa o usuário escolher
        gui.criar_mensagem_aviso(f"Simulação finalizada!\n{sim.motivo_termino}")

    def retroceder_handler():
        sim = ctx["sim"]
        if not sim:
            return
        if sim.retroceder():
            ctx["final_notificado"] = False
            gui.renderizar_estado(EstadoGUI(sim))
        else:
            gui.criar_mensagem_aviso("Já está no tick inicial (0)!")

    def editar_tarefa_handler(task_id, novos_dados):
        sim = ctx["sim"]
        if not sim:
            return False, "Abra um arquivo de configuração primeiro."
        ok, msg = sim.modificar_tarefa_retroativa(task_id, novos_dados)
        if ok:
            ctx["final_notificado"] = False
            gui.renderizar_estado(EstadoGUI(sim))
        return ok, msg

    def adicionar_tarefa_handler(linha):
        sim = ctx["sim"]
        if not sim:
            return False, "Abra um arquivo de configuração primeiro."
        tcb, erros, avisos = LeitorConfiguracao().ler_linha_tarefa(linha, [t.id for t in sim.tarefas])
        if erros:
            return False, "\n".join(erros)
        ok, msg = sim.adicionar_tarefa(tcb)
        if ok:
            ctx["final_notificado"] = False
            gui.renderizar_estado(EstadoGUI(sim))
            msg = "\n".join([msg] + avisos)
        return ok, msg

    def trocar_algoritmo_handler(nome):
        sim = ctx["sim"]
        if not sim:
            gui.criar_mensagem_aviso("Abra um arquivo de configuração primeiro.")
            return
        ok, msg = sim.trocar_escalonador(nome)
        ctx["final_notificado"] = False
        gui.renderizar_estado(EstadoGUI(sim))
        if not ok:
            gui.criar_mensagem_erro(msg)
        elif "ATENÇÃO" in msg:        # troca feita, mas o conjunto atual não passa no teste do novo algoritmo
            gui.criar_mensagem_aviso(msg)

    gui.on_carregar_ficheiro = carregar_arquivo_handler
    gui.on_avancar = avancar_handler
    gui.on_retroceder = retroceder_handler
    gui.on_editar_tarefa = editar_tarefa_handler
    gui.on_adicionar_tarefa = adicionar_tarefa_handler
    gui.on_trocar_algoritmo = trocar_algoritmo_handler
    gui.iniciar_loop()


if __name__ == "__main__":
    main()
