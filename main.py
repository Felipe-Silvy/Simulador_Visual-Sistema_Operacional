import os

from GerenciadorGrafico import GerenciadorGrafico
from escalonador import ESCALONADORES, carregar_plugins
from leitor import LeitorConfiguracao
from simulador import Simulador


class EstadoGUI:
    """
    Fotografia do simulador no formato que a interface sabe desenhar. É a única ponte entre
    motor e GUI: a GUI nunca toca no Simulador, só recebe este objeto (acoplamento mínimo).
    """

    def __init__(self, sim):
        """Fotografia somente leitura do simulador para a interface. A GUI nunca mexe no motor
        diretamente, só desenha este objeto."""
        self.tick = sim.relogio
        self.algoritmo = sim.nome_escalonador
        self.quantum = sim.quantum
        self.admissao_ativa = sim.admissao_ativa
        self.cpus = len(sim.processadores)
        self.tarefas = {str(t.id): t for t in sim.tarefas}       # id -> TCB
        self.fila_prontos = [str(t.id) for t in sim.fila_prontos]
        self.fila_aperiodicas = [str(t.id) for t in sim.fila_aperiodicas]
        self.log = list(sim.log)       # (tick, nível, texto): admissões, rejeições, edições
        # CPUs ativas e as removidas pelo usuário (estas só para o Gantt mostrar o passado delas),
        # em ordem de id para o painel de processadores não "pular" de linha.
        todas = sorted(sim.processadores + sim.processadores_removidos, key=lambda c: c.id)
        self.cpus_estado = [{
            "id": c.id,
            "tarefa_atual": str(c.tarefa_atual.id) if c.tarefa_atual else None,
            "tempo_desligado": c.tempo_desligado_acumulado,
            "ticks_desligada": set(c.ticks_desligada),
            "removida_em": c.removida_em,
        } for c in todas]
        self.servidores = [{
            "id": str(s.id), "tipo": s.tipo, "capacidade": s.capacidade_atual, "maximo": s.duracao,
            "servindo": str(s.tarefa_servida.id) if s.tarefa_servida else None, "estado": s.estado,
        } for s in sim.tarefas if s.eh_servidor()]


def main():
    # Plugins de escalonamento (pasta 'escalonadores/') precisam ser carregados antes da GUI:
    # o combobox de algoritmos é montado a partir de ESCALONADORES, e um plugin com defeito
    # vira só um aviso (req. A.4.2: novos algoritmos sem mexer no simulador).
    _, erros_plugins = carregar_plugins()

    gui = GerenciadorGrafico(titulo="Simulador SO - Visualizador", largura=1280, altura=820)
    ctx = {"sim": None, "caminho": None, "final_notificado": False}

    if erros_plugins:
        gui.criar_mensagem_aviso("Plugins de escalonamento com erro:\n" + "\n".join(erros_plugins))

    def _novo_simulador(sim):
        """Troca a simulação corrente, preservando a escolha do usuário sobre o teste de admissão."""
        anterior = ctx["sim"]
        if anterior is not None:
            sim.admissao_ativa = anterior.admissao_ativa
        ctx["sim"] = sim
        ctx["final_notificado"] = False

    def _alertar_admissao(sim, alertas_arquivo=()):
        """
        Mostra num pop-up o que o teste de escalonabilidade vai rejeitar e os avisos graves do
        arquivo. A rejeição em si continua acontecendo no tick do ingresso (req. B.3) e fica no log;
        o pop-up só garante que o usuário veja isso "antes de rodar" (cenários 6, 7 e 14).
        """
        linhas = list(alertas_arquivo)
        for tid, instante, motivo in sim.prever_admissao():
            quando = "agora" if instante <= sim.relogio else f"no ingresso (t={instante}, previsão)"
            linhas.append(f"'{tid}' será REJEITADA {quando}: {motivo}.")
        if linhas:
            gui.criar_mensagem_aviso("Atenção — o arquivo carregou, mas:\n\n" + "\n".join(linhas)
                                     + "\n\nOs detalhes ficam no log da simulação.")

    def carregar_arquivo_handler(caminho):
        """Carrega um arquivo escolhido pelo usuário. Só erros de formato impedem o carregamento.
        Retorna True/False para a GUI só atualizar o nome do arquivo quando a carga deu certo."""
        leitor = LeitorConfiguracao()
        leitor.ler(caminho)
        # Só erro de FORMATO impede o carregamento (req. A.3.3.6/3.3.7) e aí a janela de erro é
        # justificada: não existe simulação para mostrar. Avisos e rejeições do teste de
        # escalonabilidade NÃO bloqueiam: vão para o log da simulação e para o alerta abaixo.
        if leitor.erros:
            gui.criar_mensagem_erro("Erros no arquivo de configuração:\n" + "\n".join(leitor.erros))
            return False
        _novo_simulador(Simulador(leitor.num_cpus, leitor.tarefas, ESCALONADORES[leitor.escalonador](),
                                  avisos_carga=leitor.avisos, quantum=leitor.quantum))
        ctx["caminho"] = caminho
        gui.renderizar_estado(EstadoGUI(ctx["sim"]))
        _alertar_admissao(ctx["sim"], leitor.alertas)
        return True

    def novo_sistema_handler(algoritmo, quantum, cpus):
        # Sistema vazio montado pela interface (sem arquivo). Os valores chegam como texto dos
        # campos e são validados aqui, com mensagem clara (req. A.5).
        try:
            quantum, cpus = int(quantum), int(cpus)
        except (TypeError, ValueError):
            return False, "Quantum e quantidade de CPUs devem ser números inteiros."
        if quantum < 1 or cpus < 1:
            return False, "Quantum e quantidade de CPUs devem ser maiores que 0."
        classe = ESCALONADORES.get(str(algoritmo).upper())
        if classe is None:
            return False, f"Algoritmo '{algoritmo}' desconhecido."
        _novo_simulador(Simulador(cpus, [], classe(), quantum=quantum))
        ctx["caminho"] = None
        gui.renderizar_estado(EstadoGUI(ctx["sim"]))
        return True, "Sistema criado."

    def _finalizar(sim):
        """Fim da simulação: estado final, imagem do Gantt (req. A.2.4) e aviso ao usuário."""
        gui.pausar_animacao()
        gui.renderizar_estado(EstadoGUI(sim))
        if not sim.tarefas:
            gui.criar_mensagem_aviso(sim.motivo_termino)
            return
        if ctx["final_notificado"]:
            return
        ctx["final_notificado"] = True
        # A imagem é gravada sozinha ao lado do arquivo de configuração, para existir mesmo no modo
        # "Play" ou "Executar tudo" sem intervenção; se o sistema foi criado na interface (sem
        # arquivo) ou a pasta não aceita escrita (p.ex. pendrive protegido), o usuário escolhe.
        if ctx["caminho"]:
            destino = os.path.splitext(ctx["caminho"])[0] + "_gantt.svg"
            if not gui.exportar_svg_automatico(destino):
                gui.acao_exportar_svg()
        else:
            gui.acao_exportar_svg()
        sim.registrar_log("INFO", f"Simulação finalizada: {sim.motivo_termino}")
        gui.renderizar_estado(EstadoGUI(sim))
        gui.criar_mensagem_aviso(f"Simulação finalizada!\n{sim.motivo_termino}")

    # Os handlers abaixo são o "controlador": traduzem ações da GUI em chamadas ao Simulador e
    # devolvem o novo EstadoGUI. Nenhum deles contém regra de escalonamento.
    def avancar_handler():
        sim = ctx["sim"]
        if not sim:
            gui.pausar_animacao()
            gui.criar_mensagem_aviso("Abra um arquivo de configuração ou crie um novo sistema primeiro.")
            return
        if sim.avancar():
            gui.renderizar_estado(EstadoGUI(sim))
            return
        _finalizar(sim)

    def executar_tudo_handler():
        # Modo de execução completa (req. A.1.5b / A.1.5.3): roda até o fim SEM desenhar os passos
        # intermediários e mostra só o resultado final. O histórico continua sendo gravado, então
        # depois ainda é possível retroceder e examinar qualquer tick.
        sim = ctx["sim"]
        if not sim:
            gui.criar_mensagem_aviso("Abra um arquivo de configuração ou crie um novo sistema primeiro.")
            return
        sim.executar()
        _finalizar(sim)

    def retroceder_handler():
        """Volta um tick. No tick 0 avisa em vez de falhar em silêncio."""
        sim = ctx["sim"]
        if not sim:
            return
        if sim.retroceder():
            ctx["final_notificado"] = False
            gui.renderizar_estado(EstadoGUI(sim))
        else:
            gui.criar_mensagem_aviso("Já está no tick inicial (0)!")

    def editar_tarefa_handler(task_id, novos_dados):
        """Aplica a edição de uma tarefa no tick atual (req. A.3.4). O simulador valida e pode
        recusar com o motivo. Avisa se a cor ficou repetida (req. A.2.1)."""
        sim = ctx["sim"]
        if not sim:
            return False, "Abra um arquivo de configuração primeiro."
        ok, msg = sim.modificar_tarefa_retroativa(task_id, novos_dados)
        if ok:
            ctx["final_notificado"] = False
            gui.renderizar_estado(EstadoGUI(sim))
            editada = next(t for t in sim.tarefas if str(t.id) == str(task_id))
            repetida = [str(t.id) for t in sim.tarefas if t is not editada and t.cor == editada.cor]
            if repetida:   # req. A.2.1: cada tarefa deve ter uma cor diferente
                msg += f"\nAtenção: a cor {editada.cor} também é usada por {', '.join(repetida)}."
        return ok, msg

    def adicionar_tarefa_handler(linha):
        """Insere uma tarefa digitada na interface: valida com o mesmo leitor do arquivo e entrega
        ao simulador, que roda o teste de escalonabilidade na hora quando o ingresso já chegou
        (req. B.3, cenário 14)."""
        sim = ctx["sim"]
        if not sim:
            return False, "Abra um arquivo de configuração ou crie um novo sistema (botão 'Novo Sistema') primeiro."
        tcb, erros, avisos = LeitorConfiguracao().ler_linha_tarefa(linha, [t.id for t in sim.tarefas])
        if erros:
            return False, "\n".join(erros)
        repetida = [str(t.id) for t in sim.tarefas if str(t.cor).upper() == str(tcb.cor).upper()]
        if repetida:   # req. A.2.1: cada tarefa deve ter uma cor diferente (aviso, não bloqueia)
            avisos = avisos + [f"Atenção: a cor {tcb.cor} já é usada por {', '.join(repetida)}."]
        ok, msg = sim.adicionar_tarefa(tcb)
        # Renderiza também na recusa: o log passa a mostrar a inserção barrada e o motivo
        ctx["final_notificado"] = False
        gui.renderizar_estado(EstadoGUI(sim))
        if ok:
            msg = "\n".join([msg] + avisos)
        return ok, msg

    def trocar_algoritmo_handler(nome):
        """Troca o algoritmo durante a simulação. Se o conjunto atual não passa no teste do novo
        algoritmo, a troca é feita mas o usuário recebe um aviso."""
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

    def alterar_cpus_handler(n):
        """Altera a quantidade de CPUs durante a simulação e redesenha. O simulador valida (mínimo
        1) e explica a recusa."""
        sim = ctx["sim"]
        if not sim:
            return False, "Abra um arquivo de configuração ou crie um novo sistema primeiro."
        ok, msg = sim.alterar_num_cpus(n)
        ctx["final_notificado"] = False
        gui.renderizar_estado(EstadoGUI(sim))
        return ok, msg

    def alternar_admissao_handler(ativo):
        """Liga ou desliga o teste de escalonabilidade (modo diagnóstico) e redesenha o status."""
        sim = ctx["sim"]
        if not sim:
            return
        sim.definir_admissao(ativo)
        ctx["final_notificado"] = False
        gui.renderizar_estado(EstadoGUI(sim))

    gui.on_carregar_ficheiro = carregar_arquivo_handler
    gui.on_novo_sistema = novo_sistema_handler
    gui.on_avancar = avancar_handler
    gui.on_executar_tudo = executar_tudo_handler
    gui.on_retroceder = retroceder_handler
    gui.on_editar_tarefa = editar_tarefa_handler
    gui.on_adicionar_tarefa = adicionar_tarefa_handler
    gui.on_trocar_algoritmo = trocar_algoritmo_handler
    gui.on_alterar_cpus = alterar_cpus_handler
    gui.on_alternar_admissao = alternar_admissao_handler
    gui.iniciar_loop()


if __name__ == "__main__":
    main()
