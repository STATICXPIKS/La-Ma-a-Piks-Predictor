import math
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests
from kambi_feed import obtener_player_props_kambi
from api_service import detectar_etapa_liga_espn

EQUIPOS_MLB_ID = {
    "Arizona Diamondbacks": ("ari", 109), "Atlanta Braves": ("atl", 144), "Baltimore Orioles": ("bal", 110),
    "Boston Red Sox": ("bos", 111), "Chicago Cubs": ("chc", 112), "Chicago White Sox": ("cws", 145),
    "Cincinnati Reds": ("cin", 113), "Cleveland Guardians": ("cle", 114), "Colorado Rockies": ("col", 115),
    "Detroit Tigers": ("det", 116), "Houston Astros": ("hou", 117), "Kansas City Royals": ("kc", 118),
    "Los Angeles Angels": ("laa", 108), "Los Angeles Dodgers": ("lad", 119), "Miami Marlins": ("mia", 146),
    "Milwaukee Brewers": ("mil", 158), "Minnesota Twins": ("min", 142), "New York Mets": ("nym", 121),
    "New York Yankees": ("nyy", 147), "Oakland Athletics": ("oak", 133), "Philadelphia Phillies": ("phi", 143),
    "Pittsburgh Pirates": ("pit", 134), "San Diego Padres": ("sd", 135), "San Francisco Giants": ("sf", 137),
    "Seattle Mariners": ("sea", 136), "St. Louis Cardinals": ("stl", 138), "Tampa Bay Rays": ("tb", 139),
    "Texas Rangers": ("tex", 140), "Toronto Blue Jays": ("tor", 141), "Washington Nationals": ("wsh", 120)
}

_CACHE_STATS_MLB = {}


def _normalizar_nombre(nombre: str) -> str:
    n = unicodedata.normalize('NFD', nombre).encode('ascii', 'ignore').decode("utf-8")
    return "".join(c for c in n.lower() if c.isalpha())


def _obtener_stats_jugador_mlb(pid: int) -> dict:
    """Consulta promedios reales de temporada en MLB Stats API (hits, bases totales y ponches por apertura)."""
    url = f"https://statsapi.mlb.com/api/v1/people/{pid}/stats?stats=season&group=hitting,pitching"
    res = {}
    try:
        r = requests.get(url, timeout=4)
        if r.status_code != 200:
            return res
        for grp in r.json().get("stats", []):
            g_name = grp.get("group", {}).get("displayName", "")
            splits = grp.get("splits", [])
            if not splits:
                continue
            st = splits[0].get("stat", {})
            if g_name == "hitting":
                gp = max(1, int(st.get("gamesPlayed", 0)))
                if gp >= 5:
                    res["Hits"] = float(st.get("hits", 0)) / gp
                    res["Bases Totales"] = float(st.get("totalBases", 0)) / gp
            elif g_name == "pitching":
                gs = int(st.get("gamesStarted", 0))
                if gs >= 2:
                    res["Ponches"] = float(st.get("strikeOuts", 0)) / gs
    except Exception:
        pass
    return res


def _obtener_stats_equipo_mlb(team_id: int, abbr: str):
    ahora = time.time()
    cache_key = f"v2_{team_id}"
    if cache_key in _CACHE_STATS_MLB and (ahora - _CACHE_STATS_MLB[cache_key][0] < 3600):
        return _CACHE_STATS_MLB[cache_key][1]

    jugadores = {}
    url = f"https://statsapi.mlb.com/api/v1/teams/{team_id}/roster?rosterType=active"
    try:
        r = requests.get(url, timeout=5)
        if r.status_code == 200:
            activos = []
            for item in r.json().get("roster", []):
                person = item.get("person", {})
                nom = person.get("fullName")
                pid = person.get("id")
                if nom and pid:
                    activos.append((int(pid), nom))

            with ThreadPoolExecutor(max_workers=8) as executor:
                futuros = {executor.submit(_obtener_stats_jugador_mlb, pid): (pid, nom) for pid, nom in activos[:26]}
                for fut in as_completed(futuros):
                    pid, nom = futuros[fut]
                    try:
                        st = fut.result()
                    except Exception:
                        st = {}
                    key = _normalizar_nombre(nom)
                    jugadores[key] = {"nombre": nom, "equipo": abbr.upper(), "id": pid, **st}
    except Exception:
        pass

    if jugadores:
        _CACHE_STATS_MLB[cache_key] = (ahora, jugadores)
    return jugadores


def obtener_mejores_props_mlb(local: str, visitante: str, top_n: int = 6):
    props_casino = obtener_player_props_kambi("mlb", local, visitante)
    if not props_casino:
        return []

    d_loc = EQUIPOS_MLB_ID.get(local)
    d_vis = EQUIPOS_MLB_ID.get(visitante)
    if not d_loc or not d_vis:
        return []

    es_playoffs = detectar_etapa_liga_espn("baseball/mlb")
    stats_totales = {**_obtener_stats_equipo_mlb(d_loc[1], d_loc[0]), **_obtener_stats_equipo_mlb(d_vis[1], d_vis[0])}
    candidatas = []

    for p in props_casino:
        key_jug = _normalizar_nombre(p["jugador"])
        datos_atleta = stats_totales.get(key_jug)
        if not datos_atleta:
            continue

        tipo = p["tipo_prop"]
        linea = float(p["linea"])
        c_over = float(p["cuota_over"])
        c_under = float(p.get("cuota_under") or 1.90)

        media_real = float(datos_atleta.get(tipo, 0.0))
        if media_real <= 0.15:
            continue

        # En Playoffs los abridores tienen gancho más corto (-6% en ponches por apertura)
        if es_playoffs and tipo == "Ponches":
            media_real *= 0.94

        k_max = int(math.floor(linea))
        p_stat_under = sum((math.exp(-media_real) * (media_real ** k)) / math.factorial(k) for k in range(k_max + 1))
        p_stat_over = 1.0 - p_stat_under

        inv_o, inv_u = 1.0 / c_over, 1.0 / c_under
        mkt_over = inv_o / (inv_o + inv_u)
        mkt_under = inv_u / (inv_o + inv_u)

        prob_over = (p_stat_over * 0.65) + (mkt_over * 0.35)
        prob_under = (p_stat_under * 0.65) + (mkt_under * 0.35)

        ev_over = (prob_over * c_over) - 1.0
        ev_under = (prob_under * c_under) - 1.0

        if prob_over >= prob_under and 0.03 <= ev_over <= 0.18 and prob_over >= 0.54:
            lado, prob_sel, cuota_sel, ev_sel = "MÁS DE", prob_over, c_over, ev_over
        elif 0.03 <= ev_under <= 0.18 and prob_under >= 0.54:
            lado, prob_sel, cuota_sel, ev_sel = "MENOS DE", prob_under, c_under, ev_under
        else:
            continue

        score = (prob_sel * 100 * 0.70) + (ev_sel * 100 * 0.30)
        candidatas.append({
            "jugador": datos_atleta["nombre"],
            "equipo_abbr": datos_atleta["equipo"],
            "tipo_prop": tipo,
            "lado": lado,
            "linea": linea,
            "cuota": round(cuota_sel, 2),
            "prob_real": round(prob_sel * 100, 1),
            "ev": round(ev_sel * 100, 1),
            "proyeccion": round(media_real, 1),
            "_score": score
        })

    candidatas.sort(key=lambda x: x["_score"], reverse=True)
    for c in candidatas:
        c.pop("_score", None)

    return candidatas[:top_n]
