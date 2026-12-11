"""Avisos meteorológicos do Inmet, lidos na API oficial (apiprevmet3.inmet.gov.br).

Usado pelo Reel de mapa (scripts/reel.py). Roda no GitHub Actions, que alcança a API.
Cada aviso baixado vira um registro com: id, evento, severidade, cor oficial, início, fim,
códigos IBGE dos municípios e o horário em que foi conferido.

Uso avulso (só leitura): python scripts/inmet.py 56666 56671
"""
import json
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Sao_Paulo")
API = "https://apiprevmet3.inmet.gov.br"
UA = {"User-Agent": "protocolo-zero-agente (github.com/jordanobvivan97/protocolo-zero-auto)"}

# Ordem de desenho: o mais grave fica por cima.
SEVERIDADE = {"Perigo Potencial": 1, "Perigo": 2, "Grande Perigo": 3}
COR_NOME = {1: "amarelo", 2: "laranja", 3: "vermelho"}


def _data_hora(data_iso, hora):
    d = data_iso[:10]
    return datetime.fromisoformat(f"{d}T{hora}:00").replace(tzinfo=TZ)


def normalizar(aid, bruto, conferido_em):
    sev = SEVERIDADE.get(bruto.get("severidade"), 1)
    return {
        "id": str(aid),
        "evento": bruto.get("descricao", "").strip(),
        "severidade": bruto.get("severidade"),
        "nivel": sev,
        "cor_nome": COR_NOME[sev],
        "cor": bruto.get("aviso_cor") or {1: "#FFFE00", 2: "#FFA500", 3: "#F80703"}[sev],
        "inicio": _data_hora(bruto["data_inicio"], bruto["hora_inicio"]).isoformat(timespec="minutes"),
        "fim": _data_hora(bruto["data_fim"], bruto["hora_fim"]).isoformat(timespec="minutes"),
        "estados": [e.strip() for e in (bruto.get("estados") or "").split(",") if e.strip()],
        "geocodes": [g.strip() for g in (bruto.get("geocodes") or "").split(",") if g.strip()],
        "riscos": bruto.get("riscos") or [],
        "instrucoes": bruto.get("instrucoes") or [],
        "url": f"https://alertas2.inmet.gov.br/{aid}",
        "conferido_em": conferido_em,
    }


def baixar(ids):
    import requests
    agora = datetime.now(TZ).isoformat(timespec="minutes")
    out = []
    for aid in ids:
        r = requests.get(f"{API}/aviso/getByID/{aid}", headers=UA, timeout=40)
        r.raise_for_status()
        j = r.json()
        if not j or "geocodes" not in j:
            raise RuntimeError(f"aviso {aid} não encontrado na API do Inmet")
        out.append(normalizar(aid, j, agora))
    return out


if __name__ == "__main__":
    for a in baixar(sys.argv[1:]):
        a = dict(a, geocodes=f"{len(a['geocodes'])} municípios")
        print(json.dumps(a, ensure_ascii=False, indent=2))
