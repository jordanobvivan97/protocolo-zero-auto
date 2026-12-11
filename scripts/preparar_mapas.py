"""Gera assets/mapas/sul-mun.json (municípios de PR, SC e RS simplificados) a partir da malha do IBGE.

Fonte: malha municipal do IBGE redistribuída em GeoJSON por tbrugz/geodata-br (licença do IBGE: dados
públicos). Roda uma vez, ou quando o IBGE mudar a malha:
  python scripts/preparar_mapas.py pasta_com_geojs-41-mun.json_42_43
"""
import json
import sys
from pathlib import Path

from shapely import coverage_simplify, make_valid, unary_union
from shapely.geometry import mapping, shape

RAIZ = Path(__file__).resolve().parent.parent
UF = {"41": "PR", "42": "SC", "43": "RS"}
TOL = 0.004  # graus; cerca de 400 m, invisível num mapa de celular


def arred(g):
    if isinstance(g, (list, tuple)):
        if g and isinstance(g[0], (int, float)):
            return [round(g[0], 4), round(g[1], 4)]
        return [arred(x) for x in g]
    return g


def main(origem):
    feats = []
    for cod, uf in UF.items():
        dados = json.loads((Path(origem) / f"mun-{cod}.json").read_text(encoding="utf-8"))
        props = [f["properties"] for f in dados["features"]]
        geoms = [make_valid(shape(f["geometry"])) for f in dados["features"]]
        # simplificação de cobertura: bordas vizinhas continuam iguais (sem fresta nem linha dupla)
        simples = coverage_simplify(geoms, TOL)
        for pr, g in zip(props, simples):
            m = mapping(g)
            feats.append({"type": "Feature", "properties": {"id": pr["id"], "nome": pr["name"], "uf": uf, "tipo": "mun"},
                          "geometry": {"type": m["type"], "coordinates": arred(m["coordinates"])}})
        contorno = unary_union(list(simples)).buffer(0)
        m = mapping(contorno)
        feats.append({"type": "Feature", "properties": {"id": cod, "nome": uf, "uf": uf, "tipo": "uf"},
                      "geometry": {"type": m["type"], "coordinates": arred(m["coordinates"])}})
    destino = RAIZ / "assets" / "mapas" / "sul-mun.json"
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(json.dumps({"type": "FeatureCollection", "fonte": "IBGE, malha municipal (via tbrugz/geodata-br)",
                                   "features": feats}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(destino, len(feats), "municípios", destino.stat().st_size // 1024, "KB")


if __name__ == "__main__":
    main(sys.argv[1])
