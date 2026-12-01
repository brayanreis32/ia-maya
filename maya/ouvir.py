"""Microfone: espera a palavra de ativação (Vosk) e transcreve o pedido (faster-whisper)."""

import json
import queue
import threading
import time

import numpy as np
import sounddevice as sd

import config
from maya import estado

TAXA = 16000  # Vosk e Whisper trabalham com 16 kHz mono
PASTA_VOSK = "modelos/vosk-model-small-pt-0.3"

_whisper = None
_modelo_vosk = None
_trava_whisper = threading.Lock()


# Frases que acordam a Maya. Precisa ser a frase inteira (ex.: "oi maya"), não só o nome.
FRASES_PADRAO = ["oi maya", "oi maia", "ei maya", "ei maia", "olá maya", "olá maia"]

# Palavras parecidas ou comuns: ficam na gramática para "absorver" outras falas,
# assim o reconhecedor não confunde "mãe", "praia", "mas"... com "maya".
DISTRATORES = [
    "mãe", "mas", "mais", "maior", "meia", "meio", "mesmo", "praia", "saia", "raia", "maioria", "mamãe",
    "oi", "ei", "olá", "aí", "ai", "sim", "não", "que", "eu", "você", "ela", "ele", "isso", "já", "e", "é",
    "a", "o", "de", "do", "da", "um", "uma", "tá", "vai", "vamos", "hoje", "agora", "então", "tudo", "bem",
]


def _frases_ativacao():
    frases = getattr(config, "FRASES_ATIVACAO", None) or FRASES_PADRAO
    return [f.lower().strip() for f in frases]


def _ouviu_a_frase(resultado, frases, confianca_minima):
    """Confere se o resultado final tem uma das frases, palavra por palavra, com boa confiança."""
    palavras = resultado.get("result", [])
    texto = [p["word"] for p in palavras]
    for frase in frases:
        alvo = frase.split()
        for i in range(len(texto) - len(alvo) + 1):
            if texto[i : i + len(alvo)] == alvo:
                confiancas = [p.get("conf", 0) for p in palavras[i : i + len(alvo)]]
                if min(confiancas) >= confianca_minima:
                    return True
    return False


def esperar_palavra_ativacao():
    """Fica ouvindo até alguém dizer "oi Maya". Usa pouquíssima CPU e funciona offline."""
    global _modelo_vosk
    from vosk import KaldiRecognizer, Model, SetLogLevel

    if _modelo_vosk is None:
        SetLogLevel(-1)
        _modelo_vosk = Model(PASTA_VOSK)
    frases = _frases_ativacao()
    confianca_minima = getattr(config, "CONFIANCA_ATIVACAO", 0.8)
    # Gramática restrita: as frases de ativação + palavras "distratoras" + [unk] (qualquer outra coisa)
    gramatica = json.dumps(frases + DISTRATORES + ["[unk]"], ensure_ascii=False)
    reconhecedor = KaldiRecognizer(_modelo_vosk, TAXA, gramatica)
    reconhecedor.SetWords(True)  # devolve a confiança de cada palavra

    fila = queue.Queue()

    def callback(dados, frames, tempo, status):
        fila.put(bytes(dados))

    with sd.RawInputStream(samplerate=TAXA, blocksize=4000, dtype="int16", channels=1, callback=callback):
        while True:
            # Só decide com o resultado FINAL da frase (os parciais geram alarmes falsos)
            if reconhecedor.AcceptWaveform(fila.get()):
                resultado = json.loads(reconhecedor.Result())
                if resultado.get("text"):
                    print(f"[ouvi: {resultado['text']}]")
                if _ouviu_a_frase(resultado, frases, confianca_minima):
                    return


def gravar_pedido(espera_inicial=5):
    """Grava até você ficar em silêncio. Devolve o áudio como array float32,
    ou None se ninguém falar nada nos primeiros `espera_inicial` segundos."""
    blocos = []
    duracao_bloco = 0.1
    tamanho = int(TAXA * duracao_bloco)
    silencio = 0.0
    falou = False
    inicio = time.time()

    with sd.InputStream(samplerate=TAXA, channels=1, dtype="int16") as stream:
        while time.time() - inicio < config.TEMPO_MAXIMO_FALA:
            bloco, _ = stream.read(tamanho)
            blocos.append(bloco.copy())
            volume = np.sqrt(np.mean(bloco.astype(np.float32) ** 2))
            estado.nivel = min(1.0, volume / 3000)  # faz a bolha crescer com a sua voz
            if volume > config.LIMIAR_SILENCIO:
                falou = True
                silencio = 0.0
            else:
                silencio += duracao_bloco
            # Para quando você falou e depois ficou em silêncio,
            # ou se não disse nada no começo.
            if (falou and silencio >= config.SILENCIO_PARA_PARAR) or (not falou and silencio >= espera_inicial):
                break

    if not falou:
        return None
    audio = np.concatenate(blocos).flatten().astype(np.float32) / 32768.0
    return audio


def transcrever(audio):
    """Transforma o áudio em texto com o Whisper (roda no próprio notebook).
    Aceita o áudio do microfone (array) ou um arquivo de áudio (ex.: gravado no iPhone)."""
    global _whisper
    with _trava_whisper:  # PC e celular podem pedir ao mesmo tempo
        if _whisper is None:
            from faster_whisper import WhisperModel

            print("[carregando o Whisper, só demora na primeira vez...]")
            _whisper = WhisperModel(config.MODELO_WHISPER, device="cpu", compute_type="int8")
        segmentos, _ = _whisper.transcribe(audio, language="pt", beam_size=1, vad_filter=True)
        return " ".join(s.text for s in segmentos).strip()
