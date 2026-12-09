import re

from escalonador import ESCALONADORES
from tcb import TCB, PADRAO_SERVIDOR, SEM_PRAZO

# Valores padrão (req. A.3.2): usados quando o campo está ausente/vazio
ALGORITMO_PADRAO = "RM"
QUANTUM_PADRAO = 1
CPUS_PADRAO = 1
PALETA_PADRAO = ["E53935", "1E88E5", "43A047", "FB8C00", "8E24AA", "00ACC1",
                 "F4511E", "6D4C41", "7CB342", "3949AB", "D81B60", "FDD835"]

# Qualquer texto sem espaços/';' serve como ID (letras, dígitos, _ . -)
PADRAO_ID = re.compile(r"^[\w.\-]+$", re.UNICODE)
DIGITOS_HEX = set("0123456789ABCDEF")


class LeitorConfiguracao:
    """
    Lê e valida o arquivo de configuração (texto simples).
    Todos os problemas são acumulados em self.erros / self.avisos, com o número da
    linha, para serem mostrados ao usuário (req. A.3.3.6).
    """

    def __init__(self, descricao="Leitor do arquivo de configuração"):
        self.escalonador = ALGORITMO_PADRAO
        self.quantum = QUANTUM_PADRAO
        self.num_cpus = CPUS_PADRAO
        self.tarefas = []
        self.erros = []
        self.avisos = []
        self.descricao = descricao
        self._ids = set()          # IDs já usados (comparação sem diferenciar maiúsculas)

    # ------------------------------------------------------------------ arquivo
    def ler(self, caminho):
        linhas = self._carregar_linhas(caminho)
        if linhas is None:
            return
        if len(linhas) < 2:
            self.erros.append("O arquivo precisa ter ao menos 2 linhas: sistema e uma tarefa.")
            return
        self._ler_cabecalho(*linhas[0])
        for numero, texto in linhas[1:]:
            self._ler_tarefa(texto, numero)
        self._verificar_consistencia_global()

    def _carregar_linhas(self, caminho):
        """Devolve [(nº da linha original, texto)] ignorando linhas em branco."""
        for codificacao in ("utf-8-sig", "latin-1"):  # utf-8-sig remove o BOM do Windows
            try:
                with open(caminho, encoding=codificacao) as f:
                    linhas = [(n, l.strip()) for n, l in enumerate(f, 1) if l.strip()]
                if codificacao != "utf-8-sig":
                    self.avisos.append("Arquivo não estava em UTF-8; lido como Latin-1.")
                return linhas
            except UnicodeDecodeError:
                continue
            except FileNotFoundError:
                self.erros.append(f"Arquivo não encontrado: {caminho}")
            except PermissionError:
                self.erros.append(f"Sem permissão para ler: {caminho}")
            except IsADirectoryError:
                self.erros.append(f"O caminho é uma pasta, não um arquivo: {caminho}")
            except OSError as e:
                self.erros.append(f"Não foi possível ler '{caminho}': {e}")
            return None
        self.erros.append(f"Codificação de texto inválida em: {caminho}")
        return None

    @staticmethod
    def _separar(linha):
        # Campos separados por ';' (o ';' final é opcional, req. A.3.3.3); espaços são ignorados
        campos = [c.strip() for c in linha.split(";")]
        if campos and campos[-1] == "":
            campos.pop()
        return campos

    # ---------------------------------------------------------------- cabeçalho
    def _ler_cabecalho(self, numero, linha):
        campos = self._separar(linha)
        pre = f"Linha {numero}: "
        if not 1 <= len(campos) <= 3:
            self.erros.append(pre + "esperado 'algoritmo;quantum;qtde_cpus'.")
            return
        campos += [""] * (3 - len(campos))
        usados = []

        algoritmo = campos[0].upper()          # Case-insensitive (req. A.3.3.2)
        if not algoritmo:
            usados.append("algoritmo")
        elif algoritmo not in ESCALONADORES:
            self.erros.append(pre + f"algoritmo '{campos[0]}' desconhecido (disponíveis: "
                              f"{', '.join(sorted(ESCALONADORES))}).")
        else:
            self.escalonador = algoritmo

        for rotulo, texto, padrao, atributo in (("quantum", campos[1], QUANTUM_PADRAO, "quantum"),
                                                ("qtde_cpus", campos[2], CPUS_PADRAO, "num_cpus")):
            if texto == "":
                usados.append(rotulo)
                continue
            try:
                valor = int(texto)
            except ValueError:
                self.erros.append(pre + f"{rotulo} deve ser um número inteiro (recebido '{texto}').")
                continue
            if valor < 1:
                self.erros.append(pre + f"{rotulo} deve ser maior que 0.")
            else:
                setattr(self, atributo, valor)
        if usados:
            self.avisos.append(pre + f"valores padrão usados para: {', '.join(usados)}.")

    # ------------------------------------------------------------------- tarefas
    def _proxima_cor(self):
        return PALETA_PADRAO[len(self._ids) % len(PALETA_PADRAO)]

    def _inteiro(self, texto, nome, erros, padrao=None, usados=None):
        if texto == "":
            if padrao is None:
                erros.append(f"campo '{nome}' é obrigatório")
            elif usados is not None:
                usados.append(nome)
            return padrao
        try:
            return int(texto)
        except ValueError:
            erros.append(f"campo '{nome}' deve ser inteiro (recebido '{texto}')")
            return None

    def _ler_tarefa(self, linha, numero):
        pre = f"Linha {numero}: " if numero else ""
        campos = self._separar(linha)
        if len(campos) < 4:
            self.erros.append(pre + "faltam campos (mínimo: id;cor;ingresso;duracao).")
            return
        while len(campos) < 6:
            campos.append("")

        erros, usados = [], []

        # --- ID: qualquer texto válido, único (sem diferenciar maiúsculas) ---
        raw_id = campos[0]
        if not raw_id:
            erros.append("id vazio")
        elif not PADRAO_ID.match(raw_id):
            erros.append(f"id '{raw_id}' inválido (use letras, números, '_', '.' ou '-')")
        elif raw_id.upper() in self._ids:
            erros.append(f"id '{raw_id}' repetido (o id deve ser único)")

        # --- cor ---
        cor = campos[1].lstrip("#").upper()
        if cor == "":
            cor = self._proxima_cor()
            usados.append("cor")
        elif len(cor) != 6 or any(c not in DIGITOS_HEX for c in cor):
            erros.append(f"cor '{campos[1]}' inválida (use 6 dígitos hexadecimais, ex.: F0E0D0)")

        ingresso = self._inteiro(campos[2], "ingresso", erros, 0, usados)
        duracao = self._inteiro(campos[3], "duracao", erros)
        periodo = self._inteiro(campos[4], "periodo", erros, 0, usados)
        prazo = self._inteiro(campos[5], "prazo", erros, -1, None)   # -1 = "não informado"

        if erros:
            self.erros.extend(pre + e + f": '{linha}'" for e in erros)
            return

        if ingresso < 0:
            erros.append("ingresso deve ser >= 0")
        if duracao < 1:
            erros.append("duracao deve ser >= 1")
        if prazo != -1 and prazo < 1:
            erros.append("prazo deve ser >= 1")

        eh_servidor = bool(PADRAO_SERVIDOR.match(raw_id))
        sigla = raw_id[:2].upper() if eh_servidor else None
        instantes = []

        if eh_servidor:
            if sigla == "BS":
                if periodo < 0:
                    erros.append("servidor BS não aceita período negativo")
            elif periodo < 1:
                erros.append(f"servidor {sigla} precisa de periodo >= 1 (período de reposição)")
            elif duracao > periodo:
                erros.append(f"capacidade (duracao={duracao}) maior que o período ({periodo})")
        elif periodo < 0:
            instantes, e = self._ler_instantes_esporadica(campos[6:], abs(periodo))
            erros.extend(e)

        if erros:
            self.erros.extend(pre + e + f": '{linha}'" for e in erros)
            return

        # --- prazo padrão ---
        if prazo == -1:
            usados.append("prazo")
            if eh_servidor:
                prazo = periodo if periodo > 0 else duracao
            elif periodo > 0:
                prazo = periodo
            elif periodo < 0:
                prazo = abs(periodo)
            else:
                prazo = None            # aperiódica sem prazo informado: sem deadline
        if usados:
            self.avisos.append(pre + f"valores padrão usados em '{raw_id}': {', '.join(usados)}.")
        if prazo is not None and duracao > prazo:
            self.avisos.append(pre + f"'{raw_id}': duracao ({duracao}) maior que o prazo ({prazo}); "
                               "o prazo nunca será cumprido.")

        eventos = [c for c in campos[6:] if c]
        self.tarefas.append(TCB(raw_id, cor, ingresso, duracao, periodo, prazo, eventos))
        self._ids.add(raw_id.upper())

    def _ler_instantes_esporadica(self, campos_eventos, minimo):
        """Valida lista_eventos 'i1,i2,...' e o intervalo mínimo entre ocorrências (req. B.1.3)."""
        instantes, erros = [], []
        for campo in campos_eventos:
            for pedaco in campo.split(","):
                pedaco = pedaco.strip()
                if not pedaco:
                    continue
                try:
                    valor = int(pedaco)
                except ValueError:
                    erros.append(f"instante '{pedaco}' inválido na lista_eventos da esporádica")
                    continue
                if valor < 0:
                    erros.append(f"instante negativo ({valor}) na esporádica")
                instantes.append(valor)
        if not instantes and not erros:
            erros.append("esporádica precisa informar instantes na lista_eventos (ex.: 0,10,25)")
        if not erros:
            instantes.sort()
            for a, b in zip(instantes, instantes[1:]):
                if b - a < minimo:
                    erros.append(f"intervalo entre {a} e {b} é menor que o mínimo permitido ({minimo})")
        return instantes, erros

    def _verificar_consistencia_global(self):
        # Avisos que dependem do arquivo todo
        if any(t.eh_aperiodica_ou_esporadica() for t in self.tarefas) and \
                not any(t.eh_servidor() for t in self.tarefas):
            self.avisos.append("Há tarefas aperiódicas/esporádicas, mas nenhum servidor (BS/PS/DS/SS): "
                               "elas serão rejeitadas pelo teste de escalonabilidade.")
        vistas = {}
        for t in self.tarefas:
            vistas.setdefault(t.cor, []).append(t.id)
        for cor, ids in vistas.items():
            if len(ids) > 1:
                self.avisos.append(f"A cor {cor} é usada por mais de uma tarefa: {', '.join(ids)}.")

    # ---------------------------------------------- criação durante a simulação
    def ler_linha_tarefa(self, linha, ids_existentes):
        """Valida UMA linha de tarefa (mesmo formato do arquivo). Devolve (tcb|None, erros, avisos)."""
        self._ids = {str(i).upper() for i in ids_existentes}
        self.tarefas, self.erros, self.avisos = [], [], []
        self._ler_tarefa(linha.strip(), 0)
        return (self.tarefas[0] if self.tarefas else None), self.erros, self.avisos

    def __str__(self):
        return f"LeitorConfiguracao({self.descricao})"
