import importlib.util
import os
import random

# Registro dos algoritmos disponíveis (nome em MAIÚSCULAS -> classe).
# Novos algoritmos entram aqui sem mexer no simulador (req. A.4.2).
ESCALONADORES = {}


def registrar_escalonador(classe):
    """Decorador que registra uma estratégia de escalonamento pelo seu nome_politica."""
    ESCALONADORES[classe.nome_politica.upper()] = classe
    return classe


def carregar_plugins(pasta=None):
    """
    Importa todo arquivo .py da pasta 'escalonadores/' (ao lado deste arquivo).
    Cada plugin só precisa declarar uma subclasse de EscalonadorStrategy
    decorada com @registrar_escalonador. Devolve (carregados, erros).
    """
    pasta = pasta or os.path.join(os.path.dirname(os.path.abspath(__file__)), "escalonadores")
    carregados, erros = [], []
    if not os.path.isdir(pasta):
        return carregados, erros
    for nome in sorted(os.listdir(pasta)):
        if not nome.endswith(".py") or nome.startswith("_"):
            continue
        try:
            spec = importlib.util.spec_from_file_location(f"plugin_{nome[:-3]}", os.path.join(pasta, nome))
            modulo = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(modulo)
            carregados.append(nome)
        except Exception as e:  # um plugin com defeito não pode derrubar o simulador
            erros.append(f"{nome}: {e}")
    return carregados, erros


class EscalonadorStrategy:
    """
    Classe base (Strategy). O escalonador é, essencialmente, uma função que recebe as
    candidatas e devolve quais devem ocupar as CPUs. Aplica os desempates do req. A.4.3.
    """
    nome_politica = "BASE"

    def chave_prioridade(self, tcb):
        """Critério principal do algoritmo (menor valor = maior prioridade)."""
        raise NotImplementedError("O algoritmo precisa implementar chave_prioridade")

    def selecionar(self, candidatas, num_cpus, tempo):
        """Devolve (escolhidas, sorteadas): as N mais prioritárias e as decididas por sorteio."""
        # random.random() só desempata o que continuar empatado após todas as chaves
        ordenadas = sorted(candidatas, key=lambda t: (self.chave_completa(t), random.random()))
        escolhidas = ordenadas[:num_cpus]
        sorteadas = []
        if len(ordenadas) > num_cpus:
            chave_corte = self.chave_completa(ordenadas[num_cpus - 1])
            if chave_corte == self.chave_completa(ordenadas[num_cpus]):
                # O corte caiu no meio de um empate: as empatadas escolhidas ganharam no sorteio
                sorteadas = [t for t in escolhidas if self.chave_completa(t) == chave_corte]
        return escolhidas, sorteadas

    def chave_completa(self, tcb):
        """
        Critério do algoritmo + desempates (req. A.4.3), nesta ordem:
        1. quem já está executando (evita troca de contexto inútil);
        2. menor prazo; 3. chegou antes; 4. menor duração; 5. sorteio (em selecionar).
        """
        return (
            self.chave_prioridade(tcb),
            0 if tcb.estado == "EXECUTANDO" else 1,
            tcb.prazo,
            tcb.ingresso,
            tcb.duracao,
        )


@registrar_escalonador
class EscalonadorRM(EscalonadorStrategy):
    """Rate Monotonic: prioridade fixa, menor período = maior prioridade."""
    nome_politica = "RM"

    def chave_prioridade(self, tcb):
        return abs(tcb.periodo)


@registrar_escalonador
class EscalonadorEDF(EscalonadorStrategy):
    """Earliest Deadline First: prioridade dinâmica pelo prazo absoluto."""
    nome_politica = "EDF"

    def chave_prioridade(self, tcb):
        return tcb.deadline_absoluto
