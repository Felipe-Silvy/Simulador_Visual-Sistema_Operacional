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

    Regra de projeto (req. A.3.3.7): SÓ é erro de carregamento o que torna a linha impossível de
    interpretar (campo ausente, não numérico, id repetido, cor inválida, lista de esporádicas
    malformada). Um arquivo que respeita o formato mas descreve um sistema "impossível" (p.ex.
    capacidade de servidor maior que o período, carga acima da capacidade das CPUs) CARREGA
    normalmente: o leitor apenas avisa, e quem rejeita é o teste de escalonabilidade do Projeto B,
    executado pelo simulador na admissão da tarefa (admissao.py). Misturar as duas coisas faria
    arquivos válidos falharem ao abrir e esconderia a justificativa do teste no log da simulação.
    O leitor NUNCA chama admissao.py por esse motivo.
    """

    def __init__(self, descricao="Leitor do arquivo de configuração"):
        """Começa com os valores padrão (req. A.3.2), que são sobrescritos pelo que o arquivo ou a
        interface informar."""
        self.escalonador = ALGORITMO_PADRAO
        self.quantum = QUANTUM_PADRAO
        self.num_cpus = CPUS_PADRAO
        self.tarefas = []
        self.erros = []
        self.avisos = []
        # Subconjunto de `avisos` que indica um sistema que NÃO vai funcionar como descrito
        # (aperiódica sem servidor, duração > prazo, capacidade > período). O arquivo carrega
        # (req. A.3.3.7), mas a interface mostra estes num pop-up em vez de deixá-los só no log
        # (cenários 6 e 7 do checklist: "o sistema deve alertar").
        self.alertas = []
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
        # No cabeçalho, campos vazios no fim (p.ex. "RM;1;2;;") não carregam informação: são
        # descartados, para um ';' a mais não virar erro de "campos demais".
        while campos and campos[-1] == "":
            campos.pop()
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
        """Converte um campo para inteiro. Campo vazio usa o valor padrão (registrado em 'usados'
        para avisar o usuário) ou vira erro se for obrigatório. Texto não numérico vira erro com
        o valor recebido, para a mensagem ser clara (req. A.3.3.6)."""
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
        """Valida uma linha de tarefa: ID único (sem diferenciar maiúsculas), cor hexadecimal,
        inteiros, tipo pelo prefixo do ID e período (0 = aperiódica, negativo = esporádica com
        instantes validados). Erros param a linha; problemas não fatais viram avisos."""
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
        eh_servidor = bool(PADRAO_SERVIDOR.match(raw_id))
        sigla = raw_id[:2].upper() if eh_servidor else None

        # Prazo 0 = "sem deadline" para quem não tem prazo próprio (orientação do professor, seção
        # 2.8.2: "se a tarefa aperiódica não tem deadline (valor zero), usa-se FIFO"):
        #  * aperiódica (periodo 0, não servidor): vira "sem prazo", igual ao campo vazio;
        #  * BS: não tem capacidade nem prazo a cumprir, então 0 vale como "não informado".
        # Antes o leitor exigia prazo >= 1 para todos e recusava um arquivo válido (req. A.3.3.7).
        # Periódicas, esporádicas e PS/DS/SS continuam exigindo prazo >= 1: para elas 0 não tem
        # significado (o deadline venceria no próprio instante da ativação).
        aperiodica_sem_prazo = prazo == 0 and periodo == 0 and not eh_servidor
        bs_sem_prazo = prazo == 0 and eh_servidor and sigla == "BS"
        if bs_sem_prazo:
            prazo = -1
        elif prazo != -1 and prazo < 1 and not aperiodica_sem_prazo:
            erros.append("prazo deve ser >= 1")
        instantes = []

        if eh_servidor:
            if sigla == "BS":
                if periodo < 0:
                    erros.append("servidor BS não aceita período negativo")
            elif periodo < 1:
                # Sem período não há como repor capacidade nem calcular "% periodo": linha inválida
                erros.append(f"servidor {sigla} precisa de periodo >= 1 (período de reposição)")
            # capacidade > período NÃO é erro de arquivo: o formato permite, e a recusa
            # (com justificativa) é do teste de escalonabilidade na admissão. Ver aviso abaixo.
        elif periodo < 0:
            instantes, e = self._ler_instantes_esporadica(campos[6:], abs(periodo))
            erros.extend(e)

        if erros:
            self.erros.extend(pre + e + f": '{linha}'" for e in erros)
            return

        # --- prazo padrão ---
        if aperiodica_sem_prazo:
            prazo = None                # prazo 0 informado: aperiódica sem deadline (fila FIFO)
        elif prazo == -1:
            if not bs_sem_prazo:            # 0 explícito no BS não é "valor padrão usado"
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
        if eh_servidor and sigla != "BS" and duracao > periodo:
            self._alertar(pre + f"servidor '{raw_id}': capacidade ({duracao}) maior que o período "
                          f"({periodo}); o arquivo será carregado, mas o teste de escalonabilidade "
                          "vai rejeitar o servidor na admissão.")
        elif prazo is not None and duracao > prazo and not (eh_servidor and sigla == "BS"):
            self._alertar(pre + f"'{raw_id}': duracao ({duracao}) maior que o prazo ({prazo}); "
                          "o prazo nunca será cumprido.")

        eventos = [c for c in campos[6:] if c]
        if eventos and periodo >= 0:
            # Nesta versão do enunciado (v0.7) a lista_eventos só tem significado para esporádicas
            # (req. B.1.3). Ignorar em silêncio esconderia do usuário que ela não teve efeito.
            self.avisos.append(pre + f"lista_eventos de '{raw_id}' ignorada: só é usada por tarefas "
                               "esporádicas (período negativo).")
        self.tarefas.append(TCB(raw_id, cor, ingresso, duracao, periodo, prazo, eventos))
        self._ids.add(raw_id.upper())

    def _ler_instantes_esporadica(self, campos_eventos, minimo):
        """
        Valida a lista_eventos 'i1,i2,...' de uma esporádica (req. B.1.3): instantes inteiros
        >= 0, em ordem ESTRITAMENTE crescente e separados por pelo menos `minimo` (= |periodo|).

        A lista é verificada exatamente na ordem em que foi escrita; ela NÃO é ordenada antes.
        Ordenar primeiro "consertaria" em silêncio um arquivo errado (p.ex. '10,3,20') e o usuário
        nunca saberia que o arquivo não obedece ao formato.
        """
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
            for a, b in zip(instantes, instantes[1:]):
                if b < a:
                    erros.append(f"instantes fora de ordem crescente: {b} aparece depois de {a} "
                                 "(a lista_eventos deve estar em ordem crescente)")
                elif b == a:
                    erros.append(f"instante {a} repetido na lista_eventos da esporádica")
                elif b - a < minimo:
                    erros.append(f"intervalo entre {a} e {b} ({b - a}) é menor que o período "
                                 f"mínimo entre ocorrências ({minimo})")
        return instantes, erros

    def _alertar(self, texto):
        """Registra um aviso grave: fica no log, como todo aviso, e também na lista de alertas que
        a interface mostra em janela ao carregar."""
        self.avisos.append(texto)
        self.alertas.append(texto)

    def _verificar_consistencia_global(self):
        # Avisos que dependem do arquivo todo
        if any(t.eh_aperiodica_ou_esporadica() for t in self.tarefas) and \
                not any(t.eh_servidor() for t in self.tarefas):
            self._alertar("Há tarefas aperiódicas/esporádicas, mas nenhum servidor (BS/PS/DS/SS): "
                          "elas serão rejeitadas pelo teste de escalonabilidade (req. B.1.1: só "
                          "servidores executam aperiódicas).")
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
        self.tarefas, self.erros, self.avisos, self.alertas = [], [], [], []
        self._ler_tarefa(linha.strip(), 0)
        return (self.tarefas[0] if self.tarefas else None), self.erros, self.avisos

    def __str__(self):
        """Representação legível, útil em depuração."""
        return f"LeitorConfiguracao({self.descricao})"
