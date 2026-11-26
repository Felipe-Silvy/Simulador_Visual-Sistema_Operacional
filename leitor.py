import re
from tcb import TCB
from escalonador import ESCALONADORES


class LeitorConfiguracao:
    """
    Faz a leitura e validação do ficheiro de configuração de texto (.txt) fornecido pelo usuário.
    Suporta tarefas periódicas, aperiódicas, esporádicas e servidores (Projeto B).
    """
    def __init__(self, descricao="Classe que faz a leitura do arquivo txt e trata erros"):
        self.escalonador = "RM"
        self.quantum = 1
        self.num_cpus = 1
        self.tarefas = []
        self.erros = []
        self.avisos = []
        self.descricao = descricao

    def ler(self, caminho):
        try:
            with open(caminho, encoding="utf-8") as f:
                linhas = [l.strip() for l in f if l.strip()]

            if len(linhas) < 2:
                self.erros.append("O arquivo precisa ter ao menos 2 linhas: sistema e uma tarefa.")
                return

            self._ler_cabecalho(linhas[0])

            for linha in linhas[1:]:
                self._ler_tarefa(linha)

        except FileNotFoundError:
            self.erros.append(f"Arquivo não encontrado: {caminho}")
        except PermissionError:
            self.erros.append(f"Sem permissão para ler: {caminho}")
        except IsADirectoryError:
            self.erros.append(f"O caminho é uma pasta, não um arquivo: {caminho}")
        except UnicodeDecodeError:
            self.erros.append(f"Encoding inválido em: {caminho}")

    def _ler_cabecalho(self, linha):
        campos = linha.rstrip(";").split(";")

        if len(campos) != 3:
            self.erros.append("Linha 1: esperado 'algoritmo;quantum;qtde_cpus'.")
            return

        algoritmo = campos[0].strip().upper()
        if algoritmo not in ESCALONADORES:
            self.erros.append(f"Linha 1: algoritmo '{algoritmo}' desconhecido (use RM ou EDF).")
        else:
            self.escalonador = algoritmo

        try:
            quantum = int(campos[1])
            num_cpus = int(campos[2])

            if quantum < 1 or num_cpus < 1:
                self.erros.append("Linha 1: quantum e qtde_cpus devem ser maiores que 0.")
            else:
                self.quantum = quantum
                self.num_cpus = num_cpus

        except ValueError:
            self.erros.append("Linha 1: quantum e qtde_cpus devem ser números inteiros.")

    def _ler_tarefa(self, linha):
        campos = [c.strip() for c in linha.rstrip(";").split(";")]

        if len(campos) < 6:
            self.erros.append(f"Tarefa inválida (faltam campos): '{linha}'")
            return

        # Aceita ID numérico ou identificador de servidor (BSxx, PSxx, DSxx, SSxx)
        raw_id = campos[0].upper()
        if raw_id.isdigit():
            task_id = raw_id
        elif re.match(r"^(BS|PS|DS|SS)\d+$", raw_id):
            task_id = raw_id
        else:
            self.erros.append(
                f"ID inválido '{campos[0]}' (use número inteiro ou BSxx, PSxx, DSxx, SSxx): '{linha}'"
            )
            return

        try:
            ingresso = int(campos[2])
            duracao = int(campos[3])
            periodo = int(campos[4])
            prazo = int(campos[5])
        except ValueError:
            self.erros.append(f"Tarefa com valor não numérico: '{linha}'")
            return

        cor = campos[1].upper()
        digitos_hex = "0123456789ABCDEF"

        if len(cor) != 6 or any(c not in digitos_hex for c in cor):
            self.erros.append(f"Cor inválida '{campos[1]}' (use 6 dígitos hex, ex.: F0E0D0): '{linha}'")
            return

        if ingresso < 0 or duracao < 1 or prazo < 1:
            self.erros.append(f"ingresso deve ser >= 0; duracao e prazo devem ser >= 1: '{linha}'")
            return

        if any(str(t.id) == str(task_id) for t in self.tarefas):
            self.erros.append(f"Id {task_id} repetido (o id deve ser único): '{linha}'")
            return

        eventos = campos[6:]

        # Validação específica para tarefas esporádicas (periodo < 0)
        if periodo < 0:
            periodo_minimo = abs(periodo)
            instantes = []
            try:
                for ev in eventos:
                    for pedaco in ev.split(","):
                        if pedaco.strip():
                            val = int(pedaco.strip())
                            if val < 0:
                                self.erros.append(f"Instante negativo na tarefa esporádica {task_id}: '{linha}'")
                                return
                            instantes.append(val)
            except ValueError:
                self.erros.append(f"Lista de eventos inválida na tarefa esporádica {task_id}: '{linha}'")
                return

            if not instantes:
                self.erros.append(f"Tarefa esporádica {task_id} precisa informar instantes na lista_eventos.")
                return

            instantes.sort()
            for i in range(1, len(instantes)):
                if (instantes[i] - instantes[i - 1]) < periodo_minimo:
                    self.erros.append(
                        f"Tarefa esporádica {task_id}: intervalo entre {instantes[i-1]} e {instantes[i]} "
                        f"é menor que o período mínimo ({periodo_minimo})."
                    )
                    return

        self.tarefas.append(TCB(task_id, cor, ingresso, duracao, periodo, prazo, eventos))

    def __str__(self):
        return f"LeitorConfiguracao({self.descricao})"