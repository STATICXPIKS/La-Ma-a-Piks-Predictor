import os
import time
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests

ODDS_API_KEY = os.environ.get("ODDS_API_KEY", "").strip()
API_SPORTS_KEY = os.environ.get("API_SPORTS_KEY", "").strip()
OPENWEATHER_KEY = os.environ.get("OPENWEATHER_KEY", "").strip()

HEADERS_API = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json"
}

_CACHE = {}


def fetch_cached(key: str, ttl: int = 3600):
    now = time.time()
    if key in _CACHE and (now - _CACHE[key]["time"]) < ttl:
        return _CACHE[key]["data"]
    return None


def set_cached(key: str, data):
    _CACHE[key] = {"time": time.time(), "data": data}


def detectar_etapa_liga_espn(deporte_path: str) -> bool:
    """
    Detecta en vivo desde ESPN si la liga está en Playoffs / Postemporada (season.type == 3).
    deporte_path: 'basketball/nba', 'hockey/nhl', 'football/nfl'
    """
    cache_key = f"stage_{deporte_path}"
    cached = fetch_cached(cache_key, ttl=3600)
    if cached is not None:
        return cached

    es_playoffs = False
    try:
        url = f"https://site.api.espn.com/apis/site/v2/sports/{deporte_path}/scoreboard"
        r = requests.get(url, headers=HEADERS_API, timeout=4)
        if r.status_code == 200:
            data = r.json()
            season_type = data.get("season", {}).get("type", 2)
            if int(season_type) == 3:
                es_playoffs = True
            else:
                for ev in data.get("events", []):
                    st = ev.get("season", {}).get("type", 2)
                    if int(st) == 3:
                        es_playoffs = True
                        break
    except Exception:
        pass

    set_cached(cache_key, es_playoffs)
    return es_playoffs


def get_live_weather(ciudad: str):
    """Clima real en vivo por ciudad desde OpenWeatherMap (temp, viento y condición lluvia/nieve)."""
    cached = fetch_cached(f"weather_v2_{ciudad}", ttl=1800)
    if cached:
        return cached
    if not OPENWEATHER_KEY or not ciudad:
        return None

    url = "https://api.openweathermap.org/data/2.5/weather"
    params = {"q": ciudad, "appid": OPENWEATHER_KEY, "units": "imperial"}
    try:
        r = requests.get(url, params=params, timeout=5)
        if r.status_code == 200:
            d = r.json()
            weather_main = str(d.get("weather", [{}])[0].get("main", "")).lower()
            precipitacion = any(k in weather_main for k in ["rain", "snow", "drizzle", "thunderstorm", "sleet"])
            res = {
                "temp_f": float(d["main"].get("temp", 70.0)),
                "viento_mph": float(d["wind"].get("speed", 0.0)),
                "humedad": float(d["main"].get("humidity", 50.0)),
                "precipitacion": precipitacion,
                "condicion": weather_main.capitalize() or "Despejado"
            }
            set_cached(f"weather_v2_{ciudad}", res)
            return res
    except Exception as e:
        print(f"Error OpenWeather: {e}")
    return None


def _combinar_temporadas_dinamico(stats_pasada: dict, stats_actual: dict, juegos_full_temporada: int, rampa_pct: float = 0.55, peso_min: float = 0.20) -> dict:
    """
    Ponderación Bayesiana Dinámica:
    Combina la temporada pasada con la actual según cuántos juegos lleva cada equipo.
    """
    todos_abbr = set(stats_pasada.keys()) | set(stats_actual.keys())
    combinado = {}

    for abbr in todos_abbr:
        s_old = stats_pasada.get(abbr)
        s_new = stats_actual.get(abbr)

        if s_new and not s_old:
            combinado[abbr] = s_new
            continue
        if s_old and not s_new:
            combinado[abbr] = s_old
            continue

        gp_actual = s_new.get("gp", 0)
        w_new = min(0.94, max(peso_min, gp_actual / (juegos_full_temporada * rampa_pct)))
        w_old = 1.0 - w_new

        entry = {"gp": gp_actual, "peso_actual": round(w_new * 100)}
        for campo in s_new:
            if campo in ["gp", "peso_actual", "jugo_ayer", "bajas_texto"]:
                continue
            val_new = s_new.get(campo, 0.0)
            val_old = s_old.get(campo, val_new)
            if isinstance(val_new, (int, float)) and isinstance(val_old, (int, float)):
                entry[campo] = (val_new * w_new) + (val_old * w_old)
            else:
                entry[campo] = val_new

        for extra in ["jugo_ayer", "bajas_texto"]:
            if extra in s_new:
                entry[extra] = s_new[extra]

        combinado[abbr] = entry

    return combinado


# =====================================================================
# 1. NHL: TEMPORADA PASADA + ACTUAL, VENTANA L10 Y DETECCIÓN DE PLAYOFFS
# =====================================================================
def _obtener_stats_avanzadas_nhl(season_id: int) -> dict:
    url = (
        f"https://api.nhle.com/stats/rest/en/team/summary?isAggregate=false&isGame=false"
        f"&sort=%5B%7B%22property%22:%22points%22,%22direction%22:%22DESC%22%7D%5D"
        f"&start=0&limit=50&cayenneExp=seasonId={season_id}%20and%20gameTypeId=2"
    )
    datos = {}
    name_to_abbr = {
        "Anaheim Ducks": "ANA", "Boston Bruins": "BOS", "Buffalo Sabres": "BUF",
        "Calgary Flames": "CGY", "Carolina Hurricanes": "CAR", "Chicago Blackhawks": "CHI",
        "Colorado Avalanche": "COL", "Columbus Blue Jackets": "CBJ", "Dallas Stars": "DAL",
        "Detroit Red Wings": "DET", "Edmonton Oilers": "EDM", "Florida Panthers": "FLA",
        "Los Angeles Kings": "LAK", "Minnesota Wild": "MIN", "Montréal Canadiens": "MTL",
        "Montreal Canadiens": "MTL", "Nashville Predators": "NSH", "New Jersey Devils": "NJD",
        "New York Islanders": "NYI", "New York Rangers": "NYR", "Ottawa Senators": "OTT",
        "Philadelphia Flyers": "PHI", "Pittsburgh Penguins": "PIT", "San Jose Sharks": "SJS",
        "Seattle Kraken": "SEA", "St. Louis Blues": "STL", "Tampa Bay Lightning": "TBL",
        "Toronto Maple Leafs": "TOR", "Utah Hockey Club": "UTA", "Utah Mammoth": "UTA",
        "Vancouver Canucks": "VAN", "Vegas Golden Knights": "VGK", "Washington Capitals": "WSH",
        "Winnipeg Jets": "WPG"
    }
    try:
        r = requests.get(url, headers=HEADERS_API, timeout=8)
        if r.status_code == 200:
            for row in r.json().get("data", []):
                t_name = row.get("teamFullName", "")
                abbr = name_to_abbr.get(t_name)
                if not abbr:
                    continue
                gp = max(1, int(row.get("gamesPlayed", 1)))
                datos[abbr] = {
                    "gp": gp,
                    "gf_pg": float(row.get("goalsForPerGame", 3.1)),
                    "ga_pg": float(row.get("goalsAgainstPerGame", 3.1)),
                    "sf_pg": float(row.get("shotsForPerGame", 30.0)),
                    "sa_pg": float(row.get("shotsAgainstPerGame", 30.0)),
                    "pp_pct": float(row.get("powerPlayPct", 0.21)) * 100.0,
                    "pk_pct": float(row.get("penaltyKillPct", 0.80)) * 100.0,
                    "win_pct": float(row.get("pointPct", 0.50))
                }
    except Exception as e:
        print(f"Error NHL Stats REST ({season_id}): {e}")
    return datos


def _obtener_sv_porteros_nhl(abbr: str, season_str: str = "now") -> float:
    url = f"https://api-web.nhle.com/v1/club-stats/{abbr.lower()}/{season_str}"
    try:
        r = requests.get(url, headers=HEADERS_API, timeout=5)
        if r.status_code == 200:
            goalies = r.json().get("goalies", [])
            total_sa = 0.0
            total_saves = 0.0
            for g in goalies:
                sa = float(g.get("shotsAgainst", 0))
                sv_pct = float(g.get("savePctg", 0))
                if sa > 0 and sv_pct > 0.75:
                    total_sa += sa
                    total_saves += (sa * sv_pct)
            if total_sa > 0:
                return round(total_saves / total_sa, 4)
    except Exception:
        pass
    return 0.903


def _parsear_standings_nhl(url: str) -> dict:
    res = {}
    try:
        r = requests.get(url, headers=HEADERS_API, timeout=8)
        if r.status_code == 200:
            for st in r.json().get("standings", []):
                abbr = st.get("teamAbbrev", {}).get("default", "").upper()
                gp = max(1, int(st.get("gamesPlayed", 1)))
                home_gp = max(1, int(st.get("homeGamesPlayed", 1)))
                road_gp = max(1, int(st.get("roadGamesPlayed", 1)))
                l10_gp = max(1, int(st.get("l10GamesPlayed", 10)))
                res[abbr] = {
                    "gp": gp,
                    "gf_pg": float(st.get("goalFor", 0)) / gp,
                    "ga_pg": float(st.get("goalAgainst", 0)) / gp,
                    "win_pct": int(st.get("wins", 0)) / gp,
                    "home_gf_pg": float(st.get("homeGoalsFor", 0)) / home_gp,
                    "home_ga_pg": float(st.get("homeGoalsAgainst", 0)) / home_gp,
                    "road_gf_pg": float(st.get("roadGoalsFor", 0)) / road_gp,
                    "road_ga_pg": float(st.get("roadGoalsAgainst", 0)) / road_gp,
                    "l10_pct": int(st.get("l10Wins", 5)) / l10_gp,
                    "l10_gf_pg": float(st.get("l10GoalsFor", 0)) / l10_gp if st.get("l10GoalsFor") is not None else float(st.get("goalFor", 0)) / gp,
                    "l10_ga_pg": float(st.get("l10GoalsAgainst", 0)) / l10_gp if st.get("l10GoalsAgainst") is not None else float(st.get("goalAgainst", 0)) / gp,
                }
    except Exception as e:
        print(f"Error NHL Standings ({url}): {e}")
    return res


def get_nhl_real_dataset():
    cached = fetch_cached("nhl_real_dataset_full_v7", ttl=3600)
    if cached:
        return cached

    es_playoffs = detectar_etapa_liga_espn("hockey/nhl")

    hoy = datetime.utcnow()
    anio_fin_actual = hoy.year + 1 if hoy.month >= 9 else hoy.year
    anio_ini_actual = anio_fin_actual - 1
    season_actual_id = int(f"{anio_ini_actual}{anio_fin_actual}")
    season_pasada_id = int(f"{anio_ini_actual - 1}{anio_ini_actual}")

    st_pasada = _parsear_standings_nhl(f"https://api-web.nhle.com/v1/standings/{anio_ini_actual}-04-16")
    st_actual = _parsear_standings_nhl("https://api-web.nhle.com/v1/standings/now")

    adv_pasada = _obtener_stats_avanzadas_nhl(season_pasada_id)
    adv_actual = _obtener_stats_avanzadas_nhl(season_actual_id)

    equipos_keys = list(st_actual.keys()) if st_actual else list(st_pasada.keys())
    sv_pasada = {abbr: _obtener_sv_porteros_nhl(abbr, f"{season_pasada_id}/2") for abbr in equipos_keys}
    sv_actual = {abbr: _obtener_sv_porteros_nhl(abbr, "now") for abbr in equipos_keys}

    full_pasada = {}
    for abbr, base in st_pasada.items():
        adv = adv_pasada.get(abbr, {})
        full_pasada[abbr] = {
            **base,
            "sf_pg": adv.get("sf_pg", 30.2),
            "sa_pg": adv.get("sa_pg", 30.2),
            "pp_pct": adv.get("pp_pct", 21.0),
            "pk_pct": adv.get("pk_pct", 80.0),
            "sv_pct": sv_pasada.get(abbr, 0.903)
        }

    full_actual = {}
    for abbr, base in st_actual.items():
        adv = adv_actual.get(abbr, {})
        full_actual[abbr] = {
            **base,
            "sf_pg": adv.get("sf_pg", 30.2),
            "sa_pg": adv.get("sa_pg", 30.2),
            "pp_pct": adv.get("pp_pct", 21.0),
            "pk_pct": adv.get("pk_pct", 80.0),
            "sv_pct": sv_actual.get(abbr, 0.903)
        }

    equipos = _combinar_temporadas_dinamico(full_pasada, full_actual, juegos_full_temporada=82)

    partidos_historicos = []
    fechas_a_consultar = []
    base_pasada = datetime(anio_ini_actual, 4, 15)
    for d in range(45, -1, -1):
        fechas_a_consultar.append((base_pasada - timedelta(days=d)).strftime("%Y%m%d"))
    for d in range(35, 0, -1):
        fechas_a_consultar.append((hoy - timedelta(days=d)).strftime("%Y%m%d"))

    norm_map = {"LA": "LAK", "NJ": "NJD", "SJ": "SJS", "TB": "TBL", "UTAH": "UTA"}
    elo_dinamico = {abbr: 1500.0 for abbr in equipos.keys()}
    historial_goles_l10 = {abbr: {"gf": [], "ga": []} for abbr in equipos.keys()}

    for fecha_str in fechas_a_consultar:
        try:
            url_sb = f"https://site.api.espn.com/apis/site/v2/sports/hockey/nhl/scoreboard?dates={fecha_str}"
            r_sb = requests.get(url_sb, headers=HEADERS_API, timeout=4)
            if r_sb.status_code != 200:
                continue
            for ev in r_sb.json().get("events", []):
                comp = ev.get("competitions", [{}])[0]
                if not comp.get("status", {}).get("type", {}).get("completed", False):
                    continue
                comps = comp.get("competitors", [])
                if len(comps) < 2:
                    continue
                home_c = next((c for c in comps if c.get("homeAway") == "home"), None)
                away_c = next((c for c in comps if c.get("homeAway") == "away"), None)
                if not home_c or not away_c:
                    continue

                h_abbr = norm_map.get(home_c.get("team", {}).get("abbreviation", "").upper(), home_c.get("team", {}).get("abbreviation", "").upper())
                a_abbr = norm_map.get(away_c.get("team", {}).get("abbreviation", "").upper(), away_c.get("team", {}).get("abbreviation", "").upper())
                h_score = float(home_c.get("score", 0))
                a_score = float(away_c.get("score", 0))

                if h_abbr in equipos and a_abbr in equipos and h_score != a_score:
                    home_win = 1 if h_score > a_score else 0
                    elo_h = elo_dinamico[h_abbr]
                    elo_a = elo_dinamico[a_abbr]
                    exp_h = 1.0 / (1.0 + (10.0 ** ((elo_a - (elo_h + 30.0)) / 400.0)))
                    k_factor = 14.0 * (1.0 + min(1.5, abs(h_score - a_score) * 0.25))
                    elo_dinamico[h_abbr] = elo_h + k_factor * (home_win - exp_h)
                    elo_dinamico[a_abbr] = elo_a + k_factor * ((1 - home_win) - (1.0 - exp_h))

                    historial_goles_l10[h_abbr]["gf"].append(h_score)
                    historial_goles_l10[h_abbr]["ga"].append(a_score)
                    historial_goles_l10[a_abbr]["gf"].append(a_score)
                    historial_goles_l10[a_abbr]["ga"].append(h_score)

                    partidos_historicos.append({
                        "home": h_abbr,
                        "away": a_abbr,
                        "home_score": h_score,
                        "away_score": a_score,
                        "home_win": home_win
                    })
        except Exception:
            continue

    for abbr, elo_val in elo_dinamico.items():
        if abbr in equipos:
            equipos[abbr]["elo"] = round(elo_val, 1)
            rec_gf = historial_goles_l10[abbr]["gf"][-10:]
            rec_ga = historial_goles_l10[abbr]["ga"][-10:]
            if len(rec_gf) >= 4:
                equipos[abbr]["recent_gf_pg"] = sum(rec_gf) / len(rec_gf)
                equipos[abbr]["recent_ga_pg"] = sum(rec_ga) / len(rec_ga)
            else:
                equipos[abbr]["recent_gf_pg"] = equipos[abbr]["gf_pg"]
                equipos[abbr]["recent_ga_pg"] = equipos[abbr]["ga_pg"]

    dataset = {"equipos": equipos, "partidos": partidos_historicos, "es_playoffs": es_playoffs}
    if equipos:
        set_cached("nhl_real_dataset_full_v7", dataset)
    return dataset


# =====================================================================
# 2. NBA: VENTANA MÓVIL L10, DETECCIÓN DE PLAYOFFS, PACE, ORtg/DRtg Y BAJAS
# =====================================================================
NBA_ESPN_TEAM_IDS = {
    "ATL": "1", "BOS": "2", "BKN": "17", "CHA": "30", "CHI": "4", "CLE": "5",
    "DAL": "6", "DEN": "7", "DET": "8", "GSW": "9", "HOU": "10", "IND": "11",
    "LAC": "12", "LAL": "13", "MEM": "29", "MIA": "14", "MIL": "15", "MIN": "16",
    "NOP": "3", "NYK": "18", "OKC": "25", "ORL": "19", "PHI": "20", "PHX": "21",
    "POR": "22", "SAC": "23", "SAS": "24", "TOR": "28", "UTA": "26", "WAS": "27"
}


def _obtener_ppg_atleta_espn_nba(athlete_id: str) -> tuple:
    """Devuelve (pts_pg, mpg) reales de temporada regular de un atleta lesionado."""
    url = f"https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/athletes/{athlete_id}/overview"
    try:
        r = requests.get(url, headers=HEADERS_API, timeout=4)
        if r.status_code != 200:
            return 0.0, 0.0
        stats_block = r.json().get("statistics", {})
        names = stats_block.get("names", [])
        splits = stats_block.get("splits", [])
        if not names or not splits:
            return 0.0, 0.0

        fila = splits[0].get("stats", [])
        for sp in splits:
            if "regular" in str(sp.get("displayName", "")).lower() and "career" not in str(sp.get("displayName", "")).lower():
                fila = sp.get("stats", [])
                break

        pts, mpg = 0.0, 0.0
        for idx, col in enumerate(names):
            if idx >= len(fila):
                break
            try:
                val = float(str(fila[idx]).replace(",", ""))
            except ValueError:
                continue
            c_low = col.lower()
            if c_low in ["avgpoints", "pts"]:
                pts = val
            elif c_low in ["avgminutes", "min", "mpg"]:
                mpg = val
        return pts, mpg
    except Exception:
        return 0.0, 0.0


def _obtener_eficiencia_y_bajas_nba(team_id: str) -> dict:
    """
    Calcula Pace real por partido y detecta bajas oficiales (OUT / Doubtful)
    con su impacto ofensivo real en PPG.
    """
    url = f"https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/{team_id}/statistics"
    per_game_map = {}
    total_map = {}
    try:
        r = requests.get(url, headers=HEADERS_API, timeout=5)
        if r.status_code == 200:
            cats = r.json().get("results", {}).get("stats", {}).get("categories", [])
            for cat in cats:
                for st in cat.get("stats", []):
                    name = st.get("name", "")
                    if not name:
                        continue
                    if st.get("perGameValue") is not None:
                        try:
                            per_game_map[name] = float(st["perGameValue"])
                        except (ValueError, TypeError):
                            pass
                    if st.get("value") is not None:
                        try:
                            total_map[name] = float(st["value"])
                        except (ValueError, TypeError):
                            pass
    except Exception:
        pass

    gp_api = max(1.0, total_map.get("gamesPlayed", per_game_map.get("gamesPlayed", 1.0)))

    def _stat_pg(key_avg: str, key_base: str, default_val: float, max_razonable: float) -> float:
        if key_avg in per_game_map and per_game_map[key_avg] <= max_razonable:
            return per_game_map[key_avg]
        if key_base in per_game_map and per_game_map[key_base] <= max_razonable:
            return per_game_map[key_base]
        if key_avg in total_map and total_map[key_avg] <= max_razonable:
            return total_map[key_avg]
        if key_base in total_map:
            val = total_map[key_base]
            return (val / gp_api) if val > max_razonable else val
        return default_val

    fga = _stat_pg("avgFieldGoalsAttempted", "fieldGoalsAttempted", 88.5, 115.0)
    fgm = _stat_pg("avgFieldGoalsMade", "fieldGoalsMade", 41.5, 65.0)
    tpm = _stat_pg("avgThreePointFieldGoalsMade", "threePointFieldGoalsMade", 13.0, 25.0)
    fta = _stat_pg("avgFreeThrowsAttempted", "freeThrowsAttempted", 22.0, 40.0)
    oreb = _stat_pg("avgOffensiveRebounds", "offensiveRebounds", 10.5, 22.0)
    tov = _stat_pg("avgTurnovers", "turnovers", 13.8, 25.0)
    pts = _stat_pg("avgPoints", "points", 114.5, 145.0)

    pace_calc = fga + (0.44 * fta) - oreb + tov
    pace = max(94.0, min(105.5, pace_calc))
    ortg = (pts / pace) * 100.0
    efg_pct = ((fgm + 0.5 * tpm) / max(1.0, fga)) * 100.0
    ts_pct = (pts / max(1.0, 2.0 * (fga + 0.44 * fta))) * 100.0

    ajuste_pts_bajas = 0.0
    bajas_nombres = []
    url_inj = f"https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/{team_id}/injuries"
    try:
        r_inj = requests.get(url_inj, headers=HEADERS_API, timeout=5)
        if r_inj.status_code == 200:
            for item in r_inj.json().get("injuries", []):
                status = str(item.get("status", "")).lower()
                es_out = "out" in status
                es_doubtful = "doubtful" in status
                if not es_out and not es_doubtful:
                    continue
                ath = item.get("athlete", {})
                aid = str(ath.get("id", ""))
                nom = ath.get("displayName", "")
                if not aid or not nom:
                    continue
                ppg_out, mpg_out = _obtener_ppg_atleta_espn_nba(aid)
                if mpg_out >= 18.0 and ppg_out >= 9.0:
                    factor_prob_ausencia = 1.0 if es_out else 0.75
                    impacto_neto = (ppg_out - 6.0) * 0.42 * factor_prob_ausencia
                    if impacto_neto > 0:
                        ajuste_pts_bajas -= impacto_neto
                    etiqueta = "OUT" if es_out else "DOUBT"
                    bajas_nombres.append(f"{nom} ({round(ppg_out, 1)}ppg {etiqueta})")
    except Exception:
        pass

    ajuste_pts_bajas = round(max(-12.0, ajuste_pts_bajas), 2)

    return {
        "pace": round(pace, 2),
        "ortg_api": round(ortg, 2),
        "efg_pct": round(efg_pct, 2),
        "ts_pct": round(ts_pct, 2),
        "ajuste_pts_bajas": ajuste_pts_bajas,
        "bajas_texto": ", ".join(bajas_nombres[:3]) if bajas_nombres else "Sin bajas clave"
    }


def _recolectar_partidos_nba(fechas: list) -> tuple:
    equipos_raw = {}
    partidos = []
    norm_map = {"GS": "GSW", "NO": "NOP", "NY": "NYK", "SA": "SAS", "UTAH": "UTA", "WSH": "WAS"}

    for fecha_str in fechas:
        try:
            url_sb = f"https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={fecha_str}"
            r = requests.get(url_sb, headers=HEADERS_API, timeout=4)
            if r.status_code != 200:
                continue
            for ev in r.json().get("events", []):
                comp = ev.get("competitions", [{}])[0]
                if not comp.get("status", {}).get("type", {}).get("completed", False):
                    continue
                comps = comp.get("competitors", [])
                if len(comps) < 2:
                    continue
                home_c = next((c for c in comps if c.get("homeAway") == "home"), None)
                away_c = next((c for c in comps if c.get("homeAway") == "away"), None)
                if not home_c or not away_c:
                    continue

                h_abbr = norm_map.get(home_c.get("team", {}).get("abbreviation", "").upper(), home_c.get("team", {}).get("abbreviation", "").upper())
                a_abbr = norm_map.get(away_c.get("team", {}).get("abbreviation", "").upper(), away_c.get("team", {}).get("abbreviation", "").upper())

                h_score = float(home_c.get("score", 0))
                a_score = float(away_c.get("score", 0))
                if h_score <= 0 or a_score <= 0:
                    continue

                for abbr, pts_f, pts_a, es_home, gano in [
                    (h_abbr, h_score, a_score, True, h_score > a_score),
                    (a_abbr, a_score, h_score, False, a_score > h_score)
                ]:
                    if abbr not in equipos_raw:
                        equipos_raw[abbr] = {
                            "pts_f": [], "pts_a": [], "wins": 0, "gp": 0,
                            "home_f": [], "home_a": [], "road_f": [], "road_a": []
                        }
                    equipos_raw[abbr]["pts_f"].append(pts_f)
                    equipos_raw[abbr]["pts_a"].append(pts_a)
                    equipos_raw[abbr]["gp"] += 1
                    if gano:
                        equipos_raw[abbr]["wins"] += 1
                    if es_home:
                        equipos_raw[abbr]["home_f"].append(pts_f)
                        equipos_raw[abbr]["home_a"].append(pts_a)
                    else:
                        equipos_raw[abbr]["road_f"].append(pts_f)
                        equipos_raw[abbr]["road_a"].append(pts_a)

                partidos.append({
                    "fecha": fecha_str,
                    "home": h_abbr,
                    "away": a_abbr,
                    "home_score": h_score,
                    "away_score": a_score,
                    "home_win": 1 if h_score > a_score else 0
                })
        except Exception:
            continue

    equipos = {}
    for abbr, d in equipos_raw.items():
        gp = max(1, d["gp"])
        pf_avg = sum(d["pts_f"]) / gp
        pa_avg = sum(d["pts_a"]) / gp
        var_f = sum((x - pf_avg) ** 2 for x in d["pts_f"]) / gp
        std_f = max(9.5, var_f ** 0.5)

        rec_f = d["pts_f"][-10:]
        rec_a = d["pts_a"][-10:]
        recent_pf = (sum(rec_f) / len(rec_f)) if rec_f else pf_avg
        recent_pa = (sum(rec_a) / len(rec_a)) if rec_a else pa_avg

        equipos[abbr] = {
            "gp": gp,
            "pf_pg": pf_avg,
            "pa_pg": pa_avg,
            "recent_pf_pg": recent_pf,
            "recent_pa_pg": recent_pa,
            "win_pct": d["wins"] / gp,
            "std_pts": std_f,
            "home_pf_pg": (sum(d["home_f"]) / len(d["home_f"])) if d["home_f"] else pf_avg,
            "home_pa_pg": (sum(d["home_a"]) / len(d["home_a"])) if d["home_a"] else pa_avg,
            "road_pf_pg": (sum(d["road_f"]) / len(d["road_f"])) if d["road_f"] else pf_avg,
            "road_pa_pg": (sum(d["road_a"]) / len(d["road_a"])) if d["road_a"] else pa_avg,
        }
    return equipos, partidos


def get_nba_real_dataset():
    cached = fetch_cached("nba_real_dataset_full_v8", ttl=2700)
    if cached:
        return cached

    es_playoffs = detectar_etapa_liga_espn("basketball/nba")

    hoy = datetime.utcnow()
    ayer_str = (hoy - timedelta(days=1)).strftime("%Y%m%d")
    anio_ini_actual = hoy.year if hoy.month >= 10 else hoy.year - 1

    base_pasada = datetime(anio_ini_actual, 4, 12)
    fechas_pasada = [(base_pasada - timedelta(days=d)).strftime("%Y%m%d") for d in range(50, -1, -1)]
    fechas_actual = [(hoy - timedelta(days=d)).strftime("%Y%m%d") for d in range(42, 0, -1)]

    eq_pasada, part_pasada = _recolectar_partidos_nba(fechas_pasada)
    eq_actual, part_actual = _recolectar_partidos_nba(fechas_actual)

    equipos = _combinar_temporadas_dinamico(eq_pasada, eq_actual, juegos_full_temporada=82, rampa_pct=0.26, peso_min=0.35)
    partidos_historicos = part_pasada + part_actual

    equipos_jugaron_ayer = set()
    for p in part_actual:
        if p.get("fecha") == ayer_str:
            equipos_jugaron_ayer.add(p["home"])
            equipos_jugaron_ayer.add(p["away"])

    eficiencia_api = {}
    with ThreadPoolExecutor(max_workers=8) as executor:
        futuros = {
            executor.submit(_obtener_eficiencia_y_bajas_nba, tid): abbr
            for abbr, tid in NBA_ESPN_TEAM_IDS.items()
        }
        for fut in as_completed(futuros):
            abbr = futuros[fut]
            try:
                eficiencia_api[abbr] = fut.result()
            except Exception:
                eficiencia_api[abbr] = {
                    "pace": 99.0, "ortg_api": 114.0, "efg_pct": 54.0,
                    "ts_pct": 57.5, "ajuste_pts_bajas": 0.0, "bajas_texto": "Sin bajas clave"
                }

    elo_dinamico = {abbr: 1500.0 for abbr in NBA_ESPN_TEAM_IDS.keys()}
    for p in partidos_historicos:
        h_abbr, a_abbr = p["home"], p["away"]
        if h_abbr in elo_dinamico and a_abbr in elo_dinamico:
            home_win = p["home_win"]
            margen = abs(p["home_score"] - p["away_score"])
            elo_h = elo_dinamico[h_abbr]
            elo_a = elo_dinamico[a_abbr]
            exp_h = 1.0 / (1.0 + (10.0 ** ((elo_a - (elo_h + 45.0)) / 400.0)))
            k_factor = 16.0 * (1.0 + min(1.5, margen / 18.0))
            elo_dinamico[h_abbr] = elo_h + k_factor * (home_win - exp_h)
            elo_dinamico[a_abbr] = elo_a + k_factor * ((1 - home_win) - (1.0 - exp_h))

    for abbr, d in equipos.items():
        ef = eficiencia_api.get(abbr, {
            "pace": 99.0, "ortg_api": 114.0, "efg_pct": 54.0,
            "ts_pct": 57.5, "ajuste_pts_bajas": 0.0, "bajas_texto": "Sin bajas clave"
        })
        pace = ef["pace"]
        d["pace"] = pace
        d["ortg"] = round((d["pf_pg"] / pace) * 100.0, 2)
        d["drtg"] = round((d["pa_pg"] / pace) * 100.0, 2)
        d["recent_ortg"] = round((d.get("recent_pf_pg", d["pf_pg"]) / pace) * 100.0, 2)
        d["recent_drtg"] = round((d.get("recent_pa_pg", d["pa_pg"]) / pace) * 100.0, 2)
        d["home_ortg"] = round((d["home_pf_pg"] / pace) * 100.0, 2)
        d["home_drtg"] = round((d["home_pa_pg"] / pace) * 100.0, 2)
        d["road_ortg"] = round((d["road_pf_pg"] / pace) * 100.0, 2)
        d["road_drtg"] = round((d["road_pa_pg"] / pace) * 100.0, 2)
        d["efg_pct"] = ef["efg_pct"]
        d["ts_pct"] = ef["ts_pct"]
        d["ajuste_pts_bajas"] = ef["ajuste_pts_bajas"]
        d["bajas_texto"] = ef["bajas_texto"]
        d["elo"] = round(elo_dinamico.get(abbr, 1500.0) + (ef["ajuste_pts_bajas"] * 12.0), 1)
        d["jugo_ayer"] = False if es_playoffs else (abbr in equipos_jugaron_ayer)

    dataset = {"equipos": equipos, "partidos": partidos_historicos, "es_playoffs": es_playoffs}
    if equipos:
        set_cached("nba_real_dataset_full_v8", dataset)
    return dataset


# =====================================================================
# 3. NFL: DETECCIÓN DE PLAYOFFS, EFICIENCIA POR DRIVE, LESIONES Y ELO
# =====================================================================
NFL_ESPN_TEAM_IDS = {
    "ARI": "22", "ATL": "1", "BAL": "33", "BUF": "2", "CAR": "29", "CHI": "3",
    "CIN": "4", "CLE": "5", "DAL": "6", "DEN": "7", "DET": "8", "GB": "9",
    "HOU": "34", "IND": "11", "JAX": "30", "KC": "12", "LV": "13", "LAC": "24",
    "LAR": "14", "MIA": "15", "MIN": "16", "NE": "17", "NO": "18", "NYG": "19",
    "NYJ": "20", "PHI": "21", "PIT": "23", "SF": "25", "SEA": "26", "TB": "27",
    "TEN": "10", "WAS": "28"
}


def _obtener_stats_y_lesiones_nfl(team_id: str) -> dict:
    stats_map = {}
    url_stats = f"https://site.api.espn.com/apis/site/v2/sports/football/nfl/teams/{team_id}/statistics"
    try:
        r = requests.get(url_stats, headers=HEADERS_API, timeout=5)
        if r.status_code == 200:
            cats = r.json().get("results", {}).get("stats", {}).get("categories", [])
            for cat in cats:
                c_name = cat.get("name", "")
                for st in cat.get("stats", []):
                    s_name = st.get("name", "")
                    val = st.get("perGameValue") if st.get("perGameValue") is not None else st.get("value")
                    if s_name and val is not None:
                        try:
                            stats_map[f"{c_name}_{s_name}"] = float(val)
                            if s_name not in stats_map:
                                stats_map[s_name] = float(val)
                        except (ValueError, TypeError):
                            pass
    except Exception:
        pass

    ypp = stats_map.get("yardsPerPlay", 5.4)
    qb_ypa = stats_map.get("passing_yardsPerPassAttempt", stats_map.get("yardsPerPassAttempt", 6.8))
    third_down_pct = stats_map.get("thirdDownConvPct", 39.5)
    turnovers = stats_map.get("totalGiveaways", stats_map.get("turnovers", 14.0))
    takeaways = stats_map.get("totalTakeaways", 14.0)
    total_plays_pg = stats_map.get("totalPlaysPerGame", stats_map.get("offensivePlaysPerGame", 62.5))
    drives_pg = max(9.5, min(13.5, total_plays_pg / 5.75))

    factor_salud = 1.0
    bajas_clave = []
    url_inj = f"https://site.api.espn.com/apis/site/v2/sports/football/nfl/teams/{team_id}/injuries"
    try:
        r_inj = requests.get(url_inj, headers=HEADERS_API, timeout=5)
        if r_inj.status_code == 200:
            for item in r_inj.json().get("injuries", []):
                status = str(item.get("status", "")).lower()
                if "out" not in status and "injured reserve" not in status and "ir" != status:
                    continue
                ath = item.get("athlete", {})
                nombre = ath.get("displayName", "")
                pos = str(ath.get("position", {}).get("abbreviation", "")).upper()

                if pos == "QB":
                    factor_salud -= 0.14
                    bajas_clave.append(f"{nombre} (QB OUT)")
                elif pos in ["WR", "RB", "TE", "LT", "RT"]:
                    factor_salud -= 0.025
                    if len(bajas_clave) < 3:
                        bajas_clave.append(f"{nombre} ({pos} OUT)")
                elif pos in ["DE", "EDGE", "DT", "LB", "CB", "S"]:
                    factor_salud -= 0.015
    except Exception:
        pass

    return {
        "ypp": round(ypp, 2),
        "qb_ypa": round(qb_ypa, 2),
        "third_down_pct": round(third_down_pct, 1),
        "to_diff": round(takeaways - turnovers, 1),
        "plays_pg": round(total_plays_pg, 1),
        "drives_pg": round(drives_pg, 2),
        "factor_salud": round(max(0.78, factor_salud), 3),
        "bajas_texto": ", ".join(bajas_clave) if bajas_clave else "Plantilla completa"
    }


def _recolectar_temporada_nfl(year: int, max_weeks: int, es_playoffs: bool = False) -> tuple:
    equipos_raw = {}
    partidos = []

    consultas = [(2, w) for w in range(1, max_weeks + 1)]
    if es_playoffs:
        consultas.extend([(3, w) for w in range(1, 5)])

    for s_type, week in consultas:
        try:
            url_wk = f"https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?dates={year}&seasontype={s_type}&week={week}"
            r = requests.get(url_wk, headers=HEADERS_API, timeout=5)
            if r.status_code != 200:
                continue
            for ev in r.json().get("events", []):
                comp = ev.get("competitions", [{}])[0]
                if not comp.get("status", {}).get("type", {}).get("completed", False):
                    continue
                comps = comp.get("competitors", [])
                if len(comps) < 2:
                    continue
                home_c = next((c for c in comps if c.get("homeAway") == "home"), None)
                away_c = next((c for c in comps if c.get("homeAway") == "away"), None)
                if not home_c or not away_c:
                    continue

                h_abbr = home_c.get("team", {}).get("abbreviation", "").upper()
                a_abbr = away_c.get("team", {}).get("abbreviation", "").upper()
                if h_abbr == "WSH": h_abbr = "WAS"
                if a_abbr == "WSH": a_abbr = "WAS"

                h_score = float(home_c.get("score", 0))
                a_score = float(away_c.get("score", 0))

                for abbr, pts_f, pts_a, es_home, gano in [
                    (h_abbr, h_score, a_score, True, h_score > a_score),
                    (a_abbr, a_score, h_score, False, a_score > h_score)
                ]:
                    if abbr not in equipos_raw:
                        equipos_raw[abbr] = {
                            "pts_f": [], "pts_a": [], "wins": 0, "gp": 0,
                            "home_f": [], "home_a": [], "road_f": [], "road_a": []
                        }
                    equipos_raw[abbr]["pts_f"].append(pts_f)
                    equipos_raw[abbr]["pts_a"].append(pts_a)
                    equipos_raw[abbr]["gp"] += 1
                    if gano:
                        equipos_raw[abbr]["wins"] += 1
                    if es_home:
                        equipos_raw[abbr]["home_f"].append(pts_f)
                        equipos_raw[abbr]["home_a"].append(pts_a)
                    else:
                        equipos_raw[abbr]["road_f"].append(pts_f)
                        equipos_raw[abbr]["road_a"].append(pts_a)

                if h_score != a_score:
                    partidos.append({
                        "home": h_abbr,
                        "away": a_abbr,
                        "home_score": h_score,
                        "away_score": a_score,
                        "home_win": 1 if h_score > a_score else 0
                    })
        except Exception:
            continue

    equipos = {}
    for abbr, d in equipos_raw.items():
        gp = max(1, d["gp"])
        pf_avg = sum(d["pts_f"]) / gp
        pa_avg = sum(d["pts_a"]) / gp
        var_f = sum((x - pf_avg) ** 2 for x in d["pts_f"]) / gp
        std_f = max(7.0, var_f ** 0.5)

        equipos[abbr] = {
            "gp": gp,
            "pf_pg": pf_avg,
            "pa_pg": pa_avg,
            "win_pct": d["wins"] / gp,
            "std_pts": std_f,
            "home_pf_pg": (sum(d["home_f"]) / len(d["home_f"])) if d["home_f"] else pf_avg,
            "home_pa_pg": (sum(d["home_a"]) / len(d["home_a"])) if d["home_a"] else pa_avg,
            "road_pf_pg": (sum(d["road_f"]) / len(d["road_f"])) if d["road_f"] else pf_avg,
            "road_pa_pg": (sum(d["road_a"]) / len(d["road_a"])) if d["road_a"] else pa_avg,
        }
    return equipos, partidos


def get_nfl_real_dataset():
    cached = fetch_cached("nfl_real_dataset_full_v7", ttl=3600)
    if cached:
        return cached

    es_playoffs = detectar_etapa_liga_espn("football/nfl")
    hoy = datetime.utcnow()
    anio_actual = hoy.year if hoy.month >= 8 else hoy.year - 1

    eq_pasada, part_pasada = _recolectar_temporada_nfl(anio_actual - 1, max_weeks=18, es_playoffs=False)
    eq_actual, part_actual = _recolectar_temporada_nfl(anio_actual, max_weeks=18, es_playoffs=es_playoffs)

    equipos = _combinar_temporadas_dinamico(eq_pasada, eq_actual, juegos_full_temporada=17)
    partidos_historicos = part_pasada + part_actual

    avanzadas_api = {abbr: _obtener_stats_y_lesiones_nfl(tid) for abbr, tid in NFL_ESPN_TEAM_IDS.items()}

    elo_dinamico = {abbr: 1500.0 for abbr in NFL_ESPN_TEAM_IDS.keys()}
    for p in partidos_historicos:
        h_abbr, a_abbr = p["home"], p["away"]
        if h_abbr in elo_dinamico and a_abbr in elo_dinamico:
            home_win = p["home_win"]
            margen = abs(p["home_score"] - p["away_score"])
            elo_h = elo_dinamico[h_abbr]
            elo_a = elo_dinamico[a_abbr]
            exp_h = 1.0 / (1.0 + (10.0 ** ((elo_a - (elo_h + 45.0)) / 400.0)))
            k_factor = 20.0 * (1.0 + min(1.5, margen / 14.0))
            elo_dinamico[h_abbr] = elo_h + k_factor * (home_win - exp_h)
            elo_dinamico[a_abbr] = elo_a + k_factor * ((1 - home_win) - (1.0 - exp_h))

    for abbr, d in equipos.items():
        av = avanzadas_api.get(abbr, {
            "ypp": 5.4, "qb_ypa": 6.8, "third_down_pct": 39.5, "to_diff": 0.0,
            "plays_pg": 62.5, "drives_pg": 10.9, "factor_salud": 1.0, "bajas_texto": "Plantilla completa"
        })
        drives = av["drives_pg"]
        d["pts_per_drive_off"] = round(d["pf_pg"] / drives, 3)
        d["pts_per_drive_def"] = round(d["pa_pg"] / drives, 3)
        d["home_ppd_off"] = round(d["home_pf_pg"] / drives, 3)
        d["home_ppd_def"] = round(d["home_pa_pg"] / drives, 3)
        d["road_ppd_off"] = round(d["road_pf_pg"] / drives, 3)
        d["road_ppd_def"] = round(d["road_pa_pg"] / drives, 3)

        d["ypp"] = av["ypp"]
        d["qb_ypa"] = av["qb_ypa"]
        d["third_down_pct"] = av["third_down_pct"]
        d["to_diff"] = av["to_diff"]
        d["plays_pg"] = av["plays_pg"]
        d["drives_pg"] = drives
        d["factor_salud"] = av["factor_salud"]
        d["bajas_texto"] = av["bajas_texto"]
        d["elo"] = round(elo_dinamico.get(abbr, 1500.0) * av["factor_salud"], 1)

    dataset = {"equipos": equipos, "partidos": partidos_historicos, "es_playoffs": es_playoffs}
    if equipos:
        set_cached("nfl_real_dataset_full_v7", dataset)
    return dataset
