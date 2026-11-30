import math
import re
import time
import unicodedata
import requests
from kambi_feed import obtener_player_props_kambi
from api_service import get_nfl_real_dataset

EQUIPOS_NFL_ESPN = {
    "Arizona Cardinals": ("ari", "22"), "Atlanta Falcons": ("atl", "1"), "Baltimore Ravens": ("bal", "33"),
    "Buffalo Bills": ("buf", "2"), "Carolina Panthers": ("car", "29"), "Chicago Bears": ("chi", "3"),
    "Cincinnati Bengals": ("cin", "4"), "Cleveland Browns": ("cle", "5"), "Dallas Cowboys": ("dal", "6"),
    "Denver Broncos": ("den", "7"), "Detroit Lions": ("det", "8"), "Green Bay Packers": ("gb", "9"),
    "Houston Texans": ("hou", "34"), "Indianapolis Colts": ("ind", "11"), "Jacksonville Jaguars": ("jax", "30"),
    "Kansas City Chiefs": ("kc", "12"), "Las Vegas Raiders": ("lv", "13"), "Los Angeles Chargers": ("lac", "24"),
    "Los Angeles Rams": ("lar", "14"), "Miami Dolphins": ("mia", "15"), "Minnesota Vikings": ("min", "16"),
    "New England Patriots": ("ne", "17"), "New Orleans Saints": ("no", "18"), "New York Giants": ("nyg", "19"),
    "New York Jets": ("nyj", "20"), "Philadelphia Eagles": ("phi", "21"), "Pittsburgh Steelers": ("pit", "23"),
    "San Francisco 49ers": ("sf", "25"), "Seattle Seahawks": ("sea", "26"), "Tampa Bay Buccaneers": ("tb", "27"),
    "Tennessee Titans": ("ten", "10"), "Washington Commanders": ("was", "28")
}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json"
}

_CACHE_STATS_NFL = {}


def _normalizar_nombre(nombre: str) -> str:
    n = unicodedata.normalize('NFD', str(nombre)).encode('ascii', 'ignore').decode("utf-8").lower()
    n = re.sub(r'\b(jr|sr|ii|iii|iv)\b', '', n)
    return "".join(c for c in n if c.isalpha())


def _obtener_stats_equipo_nfl(team_id: str, abbr: str):
    ahora = time.time()
    cache_key = f"v2_{team_id}"
    if cache_key in _CACHE_STATS_NFL and (ahora - _CACHE_STATS_NFL[cache_key][0] < 1800):
        return _CACHE_STATS_NFL[cache_key][1]

    jugadores = {}
    jugadores_baja = set()

    url_roster = f"https://site.api.espn.com/apis/site/v2/sports/football/nfl/teams/{team_id}/roster"
    try:
        r_ros = requests.get(url_roster, headers=HEADERS, timeout=6)
        if r_ros.status_code == 200:
            for grupo in r_ros.json().get("athletes", []):
                lista_ath = grupo.get("items", [grupo]) if isinstance(grupo, dict) else []
                for ath in lista_ath:
                    nom = ath.get("displayName") or ath.get("fullName")
                    if not nom:
                        continue
                    key = _normalizar_nombre(nom)
                    injuries = ath.get("injuries", [])
                    esta_fuera = any(
                        any(tag in str(inj.get("status", "")).lower() for tag in ["out", "injured reserve", "ir", "doubtful"])
                        for inj in injuries
                    )
                    if esta_fuera:
                        jugadores_baja.add(key)
                        continue
                    jugadores[key] = {"nombre": nom, "equipo": abbr.upper()}
    except Exception:
        pass

    url_leaders = f"https://site.api.espn.com/apis/site/v2/sports/football/nfl/teams/{team_id}?enable=leaders"
    try:
        r = requests.get(url_leaders, headers=HEADERS, timeout=6)
        if r.status_code == 200:
            team_data = r.json().get("team", {})
            record_items = team_data.get("record", {}).get("items", [])
            juegos_jugados = 1
            if record_items:
                stats_rec = record_items[0].get("stats", [])
                wins = next((s.get("value", 0) for s in stats_rec if s.get("name") == "wins"), 0)
                losses = next((s.get("value", 0) for s in stats_rec if s.get("name") == "losses"), 0)
                ties = next((s.get("value", 0) for s in stats_rec if s.get("name") == "ties"), 0)
                juegos_jugados = max(1, int(wins + losses + ties))

            for cat in team_data.get("leaders", []):
                c_name = str(cat.get("name", "")).lower()
                tipo = None
                if "passingyards" in c_name:
                    tipo = "Yardas Pase"
                elif "rushingyards" in c_name:
                    tipo = "Yardas Acarreo"
                elif "receivingyards" in c_name:
                    tipo = "Yardas Recepción"
                elif "receptions" in c_name:
                    tipo = "Recepciones"

                if not tipo:
                    continue

                for lead in cat.get("leaders", []):
                    ath = lead.get("athlete", {})
                    nom = ath.get("displayName") or ath.get("fullName")
                    try:
                        total_val = float(str(lead.get("value", 0)).replace(",", ""))
                    except ValueError:
                        continue

                    if nom and total_val > 0:
                        key = _normalizar_nombre(nom)
                        if key in jugadores_baja:
                            continue
                        if key not in jugadores:
                            jugadores[key] = {"nombre": nom, "equipo": abbr.upper()}
                        es_acumulado = ("pergame" not in c_name) and (
                            total_val > 320 or (tipo == "Recepciones" and total_val > 14)
                        )
                        per_game = (total_val / juegos_jugados) if es_acumulado else total_val
                        jugadores[key][tipo] = round(per_game, 1)
    except Exception as e:
        print(f"Error stats NFL {abbr}: {e}")

    if jugadores:
        _CACHE_STATS_NFL[cache_key] = (ahora, jugadores)
    return jugadores


def _evaluar_prop_nfl(p_casino: dict, stats_equipos: dict, abbr_defecto: str, es_playoffs: bool):
    jugador_raw = p_casino["jugador"]
    tipo = p_casino["tipo_prop"]
    linea = float(p_casino["linea"])
    c_over = float(p_casino["cuota_over"])
    c_under = float(p_casino.get("cuota_under") or 1.90)

    key_norm = _normalizar_nombre(jugador_raw)
    datos_atleta = stats_equipos.get(key_norm)

    if not datos_atleta and len(key_norm) >= 6:
        for k, v in stats_equipos.items():
            if key_norm[-5:] == k[-5:] and key_norm[0] == k[0]:
                datos_atleta = v
                break

    if not datos_atleta:
        return None

    equipo_abbr = datos_atleta["equipo"]
    nombre_final = datos_atleta["nombre"]

    media_real = float(datos_atleta.get(tipo, 0))
    if media_real <= 0:
        return None

    # En Playoffs el volumen ofensivo de estrellas titulares sube ~3% pero las defensas son más cerradas
    media_adj = media_real * (1.02 if es_playoffs else 1.0)
    if abs(media_adj - linea) > max(12.0, media_adj * 0.42):
        return None

    imp_over = 1.0 / c_over
    imp_under = 1.0 / c_under
    suma_imp = imp_over + imp_under
    prob_mkt_over = imp_over / suma_imp
    prob_mkt_under = imp_under / suma_imp

    sigma = max(2.1, media_adj * 0.30)
    z = (linea - media_adj) / sigma
    p_stat_under = 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))
    p_stat_over = 1.0 - p_stat_under

    prob_over = (p_stat_over * 0.65) + (prob_mkt_over * 0.35)
    prob_under = (p_stat_under * 0.65) + (prob_mkt_under * 0.35)

    ev_over = (prob_over * c_over) - 1.0
    ev_under = (prob_under * c_under) - 1.0

    if ev_over >= ev_under and 0.03 <= ev_over <= 0.18 and prob_over >= 0.54:
        lado, prob_sel, cuota_sel, ev_sel = "MÁS DE", prob_over, c_over, ev_over
    elif 0.03 <= ev_under <= 0.18 and prob_under >= 0.54:
        lado, prob_sel, cuota_sel, ev_sel = "MENOS DE", prob_under, c_under, ev_under
    else:
        return None

    proy = int(round(media_adj))
    if lado == "MÁS DE" and proy <= linea:
        proy = int(math.ceil(linea))
    elif lado == "MENOS DE" and proy >= linea:
        proy = int(math.floor(linea))

    return {
        "jugador": nombre_final,
        "equipo_abbr": equipo_abbr,
        "tipo_prop": tipo,
        "lado": lado,
        "linea": linea,
        "cuota": round(cuota_sel, 2),
        "prob_real": round(prob_sel * 100, 1),
        "ev": round(ev_sel * 100, 1),
        "proyeccion": proy,
        "_score": (prob_sel * 100 * 0.65) + (ev_sel * 100 * 0.35)
    }


def obtener_mejores_props_nfl(local: str, visitante: str, top_n: int = 6):
    d_loc = EQUIPOS_NFL_ESPN.get(local)
    d_vis = EQUIPOS_NFL_ESPN.get(visitante)
    if not d_loc or not d_vis:
        return []

    dataset = get_nfl_real_dataset()
    es_playoffs = bool(dataset.get("es_playoffs", False))

    stats_equipos = {
        **_obtener_stats_equipo_nfl(d_loc[1], d_loc[0]),
        **_obtener_stats_equipo_nfl(d_vis[1], d_vis[0])
    }
    props_casino = obtener_player_props_kambi("nfl", local, visitante)

    candidatas = []
    if props_casino:
        for p in props_casino:
            res = _evaluar_prop_nfl(p, stats_equipos, d_loc[0].upper(), es_playoffs)
            if res:
                candidatas.append(res)

    if not candidatas and stats_equipos:
        for ath in stats_equipos.values():
            for tipo in ["Yardas Pase", "Yardas Acarreo", "Yardas Recepción", "Recepciones"]:
                media = ath.get(tipo, 0)
                if media <= 3.5:
                    continue
                linea_est = math.floor(media * 0.89) + 0.5
                sigma = max(2.0, media * 0.28)
                z = (linea_est - media) / sigma
                prob_over = 1.0 - (0.5 * (1.0 + math.erf(z / math.sqrt(2.0))))
                if prob_over >= 0.57:
                    cuota_ref = round(max(1.65, min(1.95, (1.0 / prob_over) * 1.05)), 2)
                    ev_ref = min(0.16, (prob_over * cuota_ref) - 1.0)
                    candidatas.append({
                        "jugador": ath["nombre"],
                        "equipo_abbr": ath["equipo"],
                        "tipo_prop": tipo,
                        "lado": "MÁS DE",
                        "linea": linea_est,
                        "cuota": cuota_ref,
                        "prob_real": round(prob_over * 100, 1),
                        "ev": round(ev_ref * 100, 1),
                        "proyeccion": int(round(media)),
                        "_score": (prob_over * 100 * 0.65) + (ev_ref * 100 * 0.35)
                    })

    candidatas.sort(key=lambda x: x["_score"], reverse=True)
    for c in candidatas:
        c.pop("_score", None)

    return candidatas[:top_n]
