"""Monta o Reel de mapa do Alerta explicado (1080x1920, voz sintética, MP4 pronto para a API).

Uso:
  python scripts/reel.py fila/2026-12-11/01          monta um post
  python scripts/reel.py --pendentes                 monta todo reel da fila que ainda não tem video.mp4
  python scripts/reel.py PASTA --offline             usa o aviso-inmet.json já salvo (não chama a API)
  REEL_TTS=silencio python scripts/reel.py PASTA      teste visual sem voz (duração estimada)

O post.json do Reel leva o bloco "reel":
  "reel": {
    "avisos_inmet": ["56653", "56654"],      ids dos avisos (alertas2.inmet.gov.br/<id>)
    "ufs": ["SC"],                            enquadramento do mapa: PR, SC e/ou RS
    "cenas": [
      {"tela": "Frase curta na tela", "fala": "Texto narrado.", "visual": "mapa", "destaque": ["56653"]},
      {"tela": "O que fazer hoje", "fala": "...", "visual": "ficha", "titulo": "...", "itens": ["...", "..."]}
    ],
    "cta": "Siga para receber o Protocolo 031."
  }

O fecho fixo, o carimbo PROTOCOLO, a legenda das cores, o rodapé com os números dos avisos e o
horário da conferência, a frase da Defesa Civil e a capa.jpg são colocados aqui, nunca no post.json.
As áreas pintadas vêm dos códigos IBGE de cada aviso, nas cores oficiais do Inmet; a malha é do IBGE.
"""
import asyncio
import json
import math
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent))
import render as R  # noqa: E402  identidade visual (fontes, cores, carimbo, quebra de texto)
from inmet import TZ, baixar  # noqa: E402

RAIZ = Path(__file__).resolve().parent.parent
W, H, FPS = 1080, 1920, 30
MAPA_Y0, MAPA_Y1 = 300, 1210
MW, MH = W, MAPA_Y1 - MAPA_Y0
SUPER = 1.25  # o mapa é desenhado maior para o zoom lento não borrar
ZOOM_FINAL = 1.07
TXT_X0, TXT_X1 = 84, W - 150  # direita livre: botões do Instagram ficam ali
VOZ = os.environ.get("REEL_VOZ", "pt-BR-AntonioNeural")
VELOCIDADE = os.environ.get("REEL_VELOCIDADE", "+2%")
CAPITAIS = {"SC": ("Florianópolis", -48.548, -27.595), "PR": ("Curitiba", -49.273, -25.428),
            "RS": ("Porto Alegre", -51.218, -30.035)}
UF_NOME = {"PR": "Paraná", "SC": "Santa Catarina", "RS": "Rio Grande do Sul"}
TERRA_FOCO, TERRA_VIZINHA = (54, 58, 62), (34, 37, 40)
LINHA_MUN = (24, 26, 28)


def hexrgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


# ---------- voz ----------

def duracao(arquivo):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(arquivo)],
                       capture_output=True, text=True, check=True)
    return float(r.stdout.strip())


def falar(texto, destino_wav):
    """Gera a fala em WAV 48 kHz mono e devolve a duração. Edge TTS; se falhar, Piper (offline)."""
    modo = os.environ.get("REEL_TTS", "edge")
    if modo == "silencio":
        dur = max(1.2, len(texto.split()) / 2.6)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
                        "-t", f"{dur:.2f}", str(destino_wav)], check=True)
        return dur
    mp3 = destino_wav.with_suffix(".mp3")
    try:
        import edge_tts

        async def _go():
            await edge_tts.Communicate(texto, VOZ, rate=VELOCIDADE).save(str(mp3))
        asyncio.run(_go())
        origem = mp3
    except Exception as e:  # noqa: BLE001
        print(f"Edge TTS falhou ({e}); usando Piper", file=sys.stderr)
        origem = destino_wav.with_suffix(".piper.wav")
        modelo = os.environ.get("PIPER_MODELO", str(RAIZ / ".piper" / "pt_BR-faber-medium.onnx"))
        subprocess.run(["piper", "--model", modelo, "--output_file", str(origem)], input=texto, text=True, check=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(origem), "-ar", "48000", "-ac", "1",
                    "-af", "silenceremove=start_periods=1:start_threshold=-45dB:stop_periods=-1:stop_duration=0.35:stop_threshold=-45dB:stop_silence=0.28,highpass=f=70,acompressor=threshold=-18dB:ratio=3:attack=5:release=80,loudnorm=I=-15:TP=-1.5",
                    str(destino_wav)], check=True)
    return duracao(destino_wav)


# ---------- mapa ----------

class Mapa:
    def __init__(self, ufs, avisos):
        geo = json.loads((RAIZ / "assets" / "mapas" / "sul-mun.json").read_text(encoding="utf-8"))
        self.feats = [f for f in geo["features"] if f["properties"].get("tipo", "mun") == "mun"]
        self.contornos = [f for f in geo["features"] if f["properties"].get("tipo") == "uf"]
        self.ufs = ufs
        foco = [f for f in self.feats if f["properties"]["uf"] in ufs]
        if not foco:
            raise ValueError(f"nenhum município para {ufs}")
        xs, ys = [], []
        for f in foco:
            for anel in self._aneis(f["geometry"]):
                xs += [p[0] for p in anel]
                ys += [p[1] for p in anel]
        self.lon0, self.lon1, self.lat0, self.lat1 = min(xs), max(xs), min(ys), max(ys)
        self.k = math.cos(math.radians((self.lat0 + self.lat1) / 2))
        larg, alt = (self.lon1 - self.lon0) * self.k, self.lat1 - self.lat0
        cw, ch = MW * SUPER, MH * SUPER
        pad = 0.10
        self.esc = min(cw * (1 - 2 * pad) / larg, ch * (1 - 2 * pad) / alt)
        self.ox = (cw - larg * self.esc) / 2
        self.oy = (ch - alt * self.esc) / 2
        self.cw, self.ch = int(cw), int(ch)
        self.avisos = sorted(avisos, key=lambda a: a["nivel"])
        self.base, self.camadas, self.linhas = self._desenhar()
        self.centro = self._centro()

    @staticmethod
    def _aneis(g):
        if g["type"] == "Polygon":
            return g["coordinates"]
        return [a for poly in g["coordinates"] for a in poly]

    @staticmethod
    def _polys(g):
        return [g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"]

    def xy(self, lon, lat):
        return (self.ox + (lon - self.lon0) * self.k * self.esc, self.oy + (self.lat1 - lat) * self.esc)

    def _desenhar(self):
        A = 2  # superamostragem para borda lisa
        tam = (self.cw * A, self.ch * A)

        def pts(anel):
            return [tuple(c * A for c in self.xy(*p)) for p in anel]

        base = Image.new("RGBA", tam, (0, 0, 0, 0))
        db = ImageDraw.Draw(base)
        for f in self.feats:
            cor = TERRA_FOCO if f["properties"]["uf"] in self.ufs else TERRA_VIZINHA
            for poly in self._polys(f["geometry"]):
                db.polygon(pts(poly[0]), fill=cor + (255,))
                for buraco in poly[1:]:
                    db.polygon(pts(buraco), fill=(0, 0, 0, 0))
        camadas = {}
        for a in self.avisos:
            codigos = set(a["geocodes"])
            cam = Image.new("RGBA", tam, (0, 0, 0, 0))
            dc = ImageDraw.Draw(cam)
            achou = 0
            for f in self.feats:
                if f["properties"]["uf"] in self.ufs and f["properties"]["id"] in codigos:
                    achou += 1
                    for poly in self._polys(f["geometry"]):
                        dc.polygon(pts(poly[0]), fill=hexrgb(a["cor"]) + (232,))
            a["municipios_no_mapa"] = achou
            camadas[a["id"]] = cam.resize((self.cw, self.ch), Image.LANCZOS)
        linhas = Image.new("RGBA", tam, (0, 0, 0, 0))
        dl = ImageDraw.Draw(linhas)
        for f in self.feats:
            if f["properties"]["uf"] not in self.ufs:
                continue
            for anel in self._aneis(f["geometry"]):
                dl.line(pts(anel) + [pts(anel)[0]], fill=LINHA_MUN + (150,), width=A)
        for f in self.contornos:
            largura = 4 * A if f["properties"]["uf"] in self.ufs else 2 * A
            cor = R.OFF + (255,) if f["properties"]["uf"] in self.ufs else (70, 74, 78, 255)
            for anel in self._aneis(f["geometry"]):
                dl.line(pts(anel) + [pts(anel)[0]], fill=cor, width=largura, joint="curve")
        f = R.fonte(R.MONO_B, int(25 * SUPER * A))
        for uf in self.ufs:
            nome, lon, lat = CAPITAIS[uf]
            x, y = (c * A for c in self.xy(lon, lat))
            r = 9 * A
            dl.ellipse([x - r, y - r, x + r, y + r], fill=R.GRAFITE + (255,), outline=R.OFF + (255,), width=3 * A)
            dl.text((x - dl.textlength(nome.upper(), font=f) - 20 * A, y - 16 * A), nome.upper(), font=f,
                    fill=R.OFF + (255,), stroke_width=3 * A, stroke_fill=R.GRAFITE + (255,))
        return (base.resize((self.cw, self.ch), Image.LANCZOS), camadas,
                linhas.resize((self.cw, self.ch), Image.LANCZOS))

    def _centro(self):
        """Centro do zoom: o meio das áreas em aviso (ou do mapa, se nenhuma)."""
        soma, n = [0.0, 0.0], 0
        for cam in self.camadas.values():
            bb = cam.getbbox()
            if bb:
                soma[0] += (bb[0] + bb[2]) / 2
                soma[1] += (bb[1] + bb[3]) / 2
                n += 1
        if not n:
            return self.cw / 2, self.ch / 2
        cx, cy = soma[0] / n, soma[1] / n
        return (self.cw / 2 * 0.5 + cx * 0.5, self.ch / 2 * 0.5 + cy * 0.5)

    def compor(self, fatores):
        """Mapa inteiro com cada aviso na opacidade pedida (0 a 1)."""
        img = self.base.copy()
        for a in self.avisos:
            f = fatores.get(a["id"], 1.0)
            if f <= 0:
                continue
            cam = self.camadas[a["id"]]
            if f < 1:
                cam = cam.copy()
                cam.putalpha(cam.getchannel("A").point(lambda v, f=f: int(v * f)))
            img.alpha_composite(cam)
        img.alpha_composite(self.linhas)
        return img

    _fade = None

    @classmethod
    def fade(cls):
        if cls._fade is None:
            m = Image.new("L", (MW, MH), 255)
            d = ImageDraw.Draw(m)
            for y in range(90):
                v = int(255 * (y / 90) ** 1.5)
                d.line([(0, y), (MW, y)], fill=v)
                d.line([(0, MH - 1 - y), (MW, MH - 1 - y)], fill=v)
            cls._fade = m
        return cls._fade

    def enquadrar(self, img, z):
        cx, cy = self.centro
        lw, lh = self.cw / z, self.ch / z
        cx0 = self.cw / 2 + (cx - self.cw / 2) * (1 - 1 / z) * 2
        cy0 = self.ch / 2 + (cy - self.ch / 2) * (1 - 1 / z) * 2
        x0 = min(max(cx0 - lw / 2, 0), self.cw - lw)
        y0 = min(max(cy0 - lh / 2, 0), self.ch - lh)
        out = img.resize((MW, MH), Image.BILINEAR, box=(x0, y0, x0 + lw, y0 + lh))
        a = Image.composite(out.getchannel("A"), Image.new("L", (MW, MH), 0), self.fade())
        out.putalpha(a)
        return out


# ---------- quadro ----------

def fundo(post):
    img = Image.new("RGB", (W, H), R.GRAFITE)
    d = ImageDraw.Draw(img)
    for x in range(0, W, 54):
        d.line([(x, 0), (x, H)], fill=(30, 32, 35), width=1)
    for y in range(0, H, 54):
        d.line([(0, y), (W, y)], fill=(30, 32, 35), width=1)
    f = R.fonte(R.MONO_B, 24)
    d.text((TXT_X0, 112), "ARQUIVO PZ  ·  ALERTA EXPLICADO", font=f, fill=R.CINZA)
    R.carimbo(img, f"PROTOCOLO {post['protocolo']}", (TXT_X0 + 190, 205), tam=46, angulo=-5,
              seed=hash(post["id"]) % 999)
    return img


def legenda_cores(d, avisos, y):
    f = R.fonte(R.MONO_B, 23)
    fs = R.fonte(R.MONO, 21)
    vistos = []
    for a in sorted(avisos, key=lambda a: -a["nivel"]):
        if a.get("municipios_no_mapa", 1) == 0:
            continue
        ini, fim = datetime.fromisoformat(a["inicio"]), datetime.fromisoformat(a["fim"])
        quando = (f"{ini:%d/%m} {ini:%Hh%M} a {fim:%Hh%M}" if ini.date() == fim.date()
                  else f"{ini:%d/%m} {ini:%Hh%M} a {fim:%d/%m} {fim:%Hh%M}")
        vistos.append((a, f"{a['cor_nome'].upper()} · {a['evento'].upper()}", quando))
    for a, txt, quando in vistos[:3]:
        d.rectangle([TXT_X0, y + 4, TXT_X0 + 26, y + 30], fill=hexrgb(a["cor"]), outline=R.OFF, width=2)
        d.text((TXT_X0 + 42, y + 2), txt, font=f, fill=R.OFF)
        d.text((TXT_X0 + 42 + d.textlength(txt + "  ", font=f), y + 4), quando, font=fs, fill=R.CINZA)
        y += 40
    return y


def rodape_fonte(d, avisos):
    ids = [a["id"] for a in avisos]
    lista = ids[0] if len(ids) == 1 else ", ".join(ids[:-1]) + " e " + ids[-1]
    conf = datetime.fromisoformat(avisos[0]["conferido_em"])
    txt = (f"Inmet, aviso{'s' if len(ids) > 1 else ''} {lista}, conferido{'s' if len(ids) > 1 else ''} "
           f"em {conf:%d/%m} às {conf:%Hh%M} · Mapa: IBGE")
    f = R.fonte(R.MONO, 21)
    while d.textlength(txt, font=f) > TXT_X1 - TXT_X0 + 60 and f.size > 15:
        f = R.fonte(R.MONO, f.size - 1)
    d.text((TXT_X0, 1612), txt, font=f, fill=R.CINZA)


def texto_tela(img, texto, alpha=1.0, y0=1352, y1=1590):
    if alpha <= 0:
        return
    camada = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(camada)
    f, linhas, tam = R.caber(d, texto, R.TITULO, TXT_X1 - TXT_X0, y1 - y0, 92, 50, 1.12)
    alt = len(linhas) * tam * 1.12
    y = y0 + (y1 - y0 - alt) / 2
    for linha in linhas:
        larg = d.textlength(" ".join(p for p, _ in linha), font=f)
        x = TXT_X0 + (TXT_X1 - TXT_X0 - larg) / 2
        for i, (palavra, laranja) in enumerate(linha):
            t = palavra + (" " if i < len(linha) - 1 else "")
            d.text((x, y), t, font=f, fill=(R.LARANJA if laranja else R.OFF) + (255,),
                   stroke_width=5, stroke_fill=R.GRAFITE + (255,))
            x += d.textlength(t, font=f)
        y += tam * 1.12
    if alpha < 1:
        camada.putalpha(camada.getchannel("A").point(lambda v: int(v * alpha)))
    img.paste(camada, (0, 0), camada)


def ficha(cena, progresso):
    """Ficha de papel com o checklist; itens entram um a um ao longo da cena."""
    img = Image.new("RGBA", (MW, MH), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    n_it = len(cena.get("itens", []))
    x0, y0, x1 = 70, 40, MW - 110
    y1 = min(MH - 30, y0 + 110 + (110 if cena.get("titulo") else 0) + n_it * 150 + 70)
    d.rectangle([x0 + 10, y0 + 14, x1 + 10, y1 + 14], fill=(8, 8, 9, 200))
    d.rectangle([x0, y0, x1, y1], fill=R.PAPEL + (255,), outline=(196, 188, 170, 255), width=2)
    for fy in (y0 + 90, y1 - 90):
        d.ellipse([x0 + 22, fy - 11, x0 + 44, fy + 11], fill=R.GRAFITE + (255,))
    fm = R.fonte(R.MONO_B, 24)
    d.text((x0 + 80, y0 + 40), (cena.get("etiqueta") or "O QUE FAZER").upper(), font=fm, fill=R.TINTA_SUAVE)
    d.line([(x0 + 80, y0 + 82), (x1 - 48, y0 + 82)], fill=R.TINTA, width=3)
    y = y0 + 110
    if cena.get("titulo"):
        y, _ = R.bloco(d, (x0 + 80, y), cena["titulo"], R.TITULO, x1 - x0 - 130, 200, 64, 40, R.TINTA, 1.1)
        y += 26
    itens = cena.get("itens", [])
    n = len(itens)
    lado = 40
    espaco = min(150, (y1 - 40 - y) / max(n, 1))
    for i, item in enumerate(itens):
        if progresso < (i + 0.2) / (n + 0.6):
            break
        marcado = progresso >= (i + 0.9) / (n + 0.6)
        R.caixa_marcada(d, x0 + 80, y + 6, lado, marcado, i)
        R.bloco(d, (x0 + 80 + lado + 28, y), item, R.CORPO_B, x1 - x0 - 210 - lado, espaco - 10, 40, 26, R.TINTA, 1.18)
        y += espaco
    return img


# ---------- montagem ----------

def carregar_avisos(pasta, spec, offline):
    salvo = pasta / "aviso-inmet.json"
    if offline and salvo.exists():
        return json.loads(salvo.read_text(encoding="utf-8"))
    avisos = baixar(spec["avisos_inmet"])
    salvo.write_text(json.dumps(avisos, ensure_ascii=False, indent=1), encoding="utf-8")
    return avisos


def conferir_validade(pasta, post, avisos):
    h, m = map(int, post["horario"].split(":"))
    sai = datetime.fromisoformat(pasta.parent.name).replace(hour=h, minute=m, tzinfo=TZ)
    fim = max(datetime.fromisoformat(a["fim"]) for a in avisos)
    if sai >= fim and not post.get("reel", {}).get("aviso_encerrado_ok"):
        raise RuntimeError(f"os avisos terminam em {fim:%d/%m %Hh%M} e o post sai em {sai:%d/%m %Hh%M}: "
                           "reescreva no passado ('o que esse alerta ensinou') e marque reel.aviso_encerrado_ok")


def montar(pasta, offline=False):
    pasta = Path(pasta).resolve()
    post = json.loads((pasta / "post.json").read_text(encoding="utf-8"))
    spec = post["reel"]
    avisos = carregar_avisos(pasta, spec, offline)
    conferir_validade(pasta, post, avisos)
    mapa = Mapa(spec.get("ufs", ["SC"]), avisos)
    vazios = [a["id"] for a in avisos if a["municipios_no_mapa"] == 0]
    if vazios:
        raise RuntimeError(f"aviso(s) {vazios} não pegam nenhum município de {spec.get('ufs')}: confira ids e ufs")

    cenas = list(spec["cenas"]) + [{
        "tela": "Protocolo arquivado.\n**" + spec["cta"] + "**",
        "fala": R.MARCA["fecho_fixo"] + " " + spec["cta"], "visual": "fecho"}]
    tmp = Path(tempfile.mkdtemp(prefix="reel-"))
    durs = []
    for i, c in enumerate(cenas):
        wav = tmp / f"c{i:02d}.wav"
        d = falar(c["fala"], wav)
        dur = d + (0.5 if i == 0 else 0.32)
        durs.append(dur)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), "-af",
                        f"adelay={250 if i == 0 else 90}:all=1,apad", "-t", f"{dur:.3f}", "-ar", "48000", "-ac", "1",
                        str(tmp / f"p{i:02d}.wav")], check=True)
    total = sum(durs)
    if total > 58:
        raise RuntimeError(f"Reel com {total:.0f}s: corte a narração (alvo 20 a 35s)")
    (tmp / "lista.txt").write_text("".join(f"file 'p{i:02d}.wav'\n" for i in range(len(cenas))))
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(tmp / "lista.txt"),
                    str(tmp / "audio.wav")], check=True)

    base = fundo(post)
    bd = ImageDraw.Draw(base)
    y_leg = legenda_cores(bd, avisos, MAPA_Y1 + 16)
    rodape_fonte(bd, avisos)
    ids = [a["id"] for a in avisos]

    video = pasta / "video.mp4"
    proc = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                             "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-i", str(tmp / "audio.wav"),
                             "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
                             "-profile:v", "high", "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
                             "-movflags", "+faststart", "-shortest", str(video)], stdin=subprocess.PIPE)
    t_global, capa = 0.0, None
    cache = {}
    for i, (c, dur) in enumerate(zip(cenas, durs)):
        n = int(round(dur * FPS))
        destaque = set(c.get("destaque") or ids)
        for k in range(n):
            t = k / FPS
            z = 1 + (ZOOM_FINAL - 1) * min(1, (t_global + t) / total)
            if i == 0:
                rev = min(1.0, max(0.0, (t - 0.25) / 0.9))
                fat = {a: rev * (1 if a in destaque else 0.35) for a in ids}
            else:
                fat = {a: (1 if a in destaque else 0.35) for a in ids}
            chave = tuple(sorted((a, round(v, 2)) for a, v in fat.items()))
            if chave not in cache:
                cache.clear()
                cache[chave] = mapa.compor(fat)
            frame = base.copy()
            m = mapa.enquadrar(cache[chave], z)
            if c.get("visual") == "fecho":
                esc = Image.blend(m.convert("RGB"), Image.new("RGB", m.size, R.GRAFITE), min(0.88, t / 0.4 * 0.88))
                frame.paste(esc, (0, MAPA_Y0), m)
            else:
                frame.paste(m.convert("RGB"), (0, MAPA_Y0), m)
            if c.get("visual") == "ficha":
                entra = min(1.0, t / 0.3)
                fic = ficha(c, min(1.0, t / max(dur - 0.6, 0.5)))
                if entra < 1:
                    fic.putalpha(fic.getchannel("A").point(lambda v, e=entra: int(v * e)))
                frame.paste(fic, (0, MAPA_Y0 + int((1 - entra) * 40)), fic)
            if c.get("visual") == "fecho":
                fd = ImageDraw.Draw(frame)
                fm = R.fonte(R.MONO, 24)
                frase = R.MARCA["frase_defesa_civil"]
                fd.text(((W - fd.textlength(frase, font=fm)) / 2, MAPA_Y0 + 560), frase, font=fm, fill=R.CINZA)
                texto_tela(frame, "Sua família está um passo à frente.", min(1, t / 0.25), MAPA_Y0 + 260,
                           MAPA_Y0 + 520)
            texto_tela(frame, c["tela"], min(1.0, t / 0.2) if t_global + t > 0.1 else 1.0)
            proc.stdin.write(frame.tobytes())
            if i == 0 and capa is None and t >= min(dur - 0.05, 1.6):
                capa = frame.copy()
        t_global += n / FPS
    proc.stdin.close()
    if proc.wait():
        raise RuntimeError("ffmpeg falhou ao gerar o vídeo")
    (capa or frame).save(pasta / "capa.jpg", quality=90)
    mb = video.stat().st_size / 1e6
    if mb > 19:
        raise RuntimeError(f"video.mp4 com {mb:.1f} MB: acima do limite do jsDelivr (20 MB)")
    print(f"{pasta.relative_to(RAIZ)}: video.mp4 {t_global:.1f}s, {mb:.1f} MB, capa.jpg")
    return video


def pendentes():
    out = []
    for pj in sorted((RAIZ / "fila").glob("*/*/post.json")):
        p = json.loads(pj.read_text(encoding="utf-8"))
        if p.get("tipo") == "reel" and p.get("reel") and not (pj.parent / "video.mp4").exists():
            out.append(pj.parent)
    return out


def main():
    args = sys.argv[1:]
    offline = "--offline" in args
    pastas = pendentes() if "--pendentes" in args else [Path(a) for a in args if not a.startswith("--")]
    if not pastas:
        print("Nenhum reel de mapa para montar.")
        return
    erros = 0
    for p in pastas:
        try:
            montar(p, offline)
        except Exception as e:  # noqa: BLE001
            erros += 1
            print(f"ERRO em {p}: {e}", file=sys.stderr)
    sys.exit(1 if erros else 0)


if __name__ == "__main__":
    main()
