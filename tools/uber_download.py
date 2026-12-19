#!/usr/bin/env python3
"""Descarga automatica de facturas de Uber via la API interna del sitio.

Metodo (verificado 2026-12-18):
  1. Lee la lista de viajes del JSON que la misma pagina pide (graphql 'activities').
  2. Por cada viaje del rango, llama GetInvoiceFiles (con el csrf que usa la app)
     y baja el PDF firmado de 'files[0]'.
  Sin clicks, sin lotes, sin esperas de UI.

Uso:
    python tools/uber_download.py --desde 2026-12-07 --hasta 2026-12-11
    --listar   solo lista viajes y si tienen factura

Requisitos:  pip install playwright  y  python -m playwright install chromium
"""

from __future__ import annotations

import argparse
import re
import sys
import time
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

MESES_ES = {
    "ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6,
    "jul": 7, "ago": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dic": 12,
}

QUERY_INVOICE_FILES = (
    "query GetInvoiceFiles($tripUUID: ID!) {\n"
    "  invoiceFiles(tripUUID: $tripUUID) {\n"
    "    archiveURL\n"
    "    files {\n"
    "      downloadURL\n"
    "      __typename\n"
    "    }\n"
    "    __typename\n"
    "  }\n"
    "}"
)

# la consulta en una sola linea (la de varias lineas no pasa por el evaluate)
QUERY_ONELINE = (
    "query GetInvoiceFiles($tripUUID: ID!) { "
    "invoiceFiles(tripUUID: $tripUUID) { "
    "archiveURL files { downloadURL __typename } __typename } }"
)

# plantilla JS con la consulta como string JSON escapado (los guiones y $
# de la consulta no pueden ir directo en el codigo)
QUERY_JS = (
    "query GetInvoiceFiles($tripUUID: ID!) { invoiceFiles(tripUUID: $tripUUID) "
    "{ archiveURL files { downloadURL __typename } __typename } }"
)


def parse_date(text: str, por_defecto: date | None = None) -> date:
    """acepta: 15 (dia del mes por defecto, ano = por_defecto o el actual),
    15-12, 15/12 (dia/mes), 2026-12-07, 07/12/2026."""
    t = text.strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(t, fmt).date()
        except ValueError:
            continue
    anno_def = por_defecto.year if por_defecto else date.today().year
    m = re.fullmatch(r"(\d{1,2})", t)
    if m:
        dia = int(m.group(1))
        if 1 <= dia <= 31:
            # dia solo: mes por defecto = mes actual; si ese dia ya paso este
            # mes y falta menos de 20 dias para fin de ano, es del mes pasado
            # (evita歧iguedad tipo 'escribi 7 en enero para julio pasado'...
            # simpler: mes actual, y si la fecha resulta futura la anterior)
            hoy = date.today()
            try:
                f = date(hoy.year, hoy.month, dia)
            except ValueError:
                f = None
            if f is not None and f > hoy + timedelta(days=1) and hoy.month > 1:
                f = date(hoy.year, hoy.month - 1, dia)
            if f is not None:
                return f
    m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})", t)
    if m:
        dia, mes = int(m.group(1)), int(m.group(2))
        if 1 <= mes <= 12 and 1 <= dia <= 31:
            try:
                return date(anno_def, mes, dia)
            except ValueError:
                pass
    raise SystemExit(f"Fecha no entendida: {text!r}. Escribe 15, o 15/12, o 2026-12-07.")


def parse_dias_lista(text: str, por_defecto: date | None = None) -> list[date]:
    """'15,16,17' o '15 16 17' -> [date, ...] con el mes/ano por defecto.
    Si un elemento trae mes (15/12) o fecha completa, se respeta."""
    partes = [p for p in re.split(r"[,;\s]+", text.strip()) if p]
    if not partes:
        raise SystemExit("No escribiste ningun dia.")
    return sorted(parse_date(p, por_defecto) for p in partes)


def esperar_sesion(page) -> None:
    page.goto("https://riders.uber.com/trips", wait_until="domcontentloaded")
    page.wait_for_timeout(4000)
    url = page.url.lower()
    if "login" in url or "signin" in url or "auth" in url:
        print("=" * 62)
        print("INICIA SESION EN LA VENTANA DE UBER QUE SE ABRIO.")
        print("Tienes 5 minutos. La sesion queda guardada para la proxima.")
        print("=" * 62)
        deadline = time.time() + 300
        while time.time() < deadline:
            page.wait_for_timeout(2000)
            if "/trips" in page.url and "login" not in page.url.lower():
                print("Sesion detectada.\n")
                page.wait_for_timeout(3000)
                return
        raise SystemExit("No se detecto la sesion. Vuelve a intentar.")
    print("Sesion guardada reutilizada.\n")


QUERY_ACTIVITIES = (
    "query Activities($cityID: Int, $endTimeMs: Float, $includeOngoing: Boolean = false, "
    "$includePast: Boolean = true, $includeUpcoming: Boolean = true, $limit: Int = 5, "
    "$nextPageToken: String, $orderTypes: [RVWebCommonActivityOrderType!] = [RIDES, TRAVEL], "
    "$profileType: RVWebCommonActivityProfileType = PERSONAL, $startTimeMs: Float) { "
    "activities(cityID: $cityID) { cityID "
    "ongoing @include(if: $includeOngoing) { activities { uuid subtitle description title cardURL __typename } __typename } "
    "past(endTimeMs: $endTimeMs, limit: $limit, nextPageToken: $nextPageToken, orderTypes: $orderTypes, profileType: $profileType, startTimeMs: $startTimeMs) "
    "@include(if: $includePast) { activities { uuid subtitle description title cardURL __typename } nextPageToken __typename } "
    "upcoming @include(if: $includeUpcoming) { activities { uuid subtitle description title cardURL __typename } __typename } "
    "__typename } }"
)


def fecha_de_subtitle(sub: str) -> date | None:
    """'11 dic · 17:44' -> date. El anio se corrige si cae en el futuro."""
    m = re.search(r"(\d{1,2})\s+(ene|feb|mar|abr|may|jun|jul|ago|sep|sept|oct|nov|dic)", sub.lower())
    if not m:
        return None
    fecha = date(date.today().year, MESES_ES[m.group(2)], int(m.group(1)))
    if fecha > date.today() + timedelta(days=1):
        fecha = date(fecha.year - 1, fecha.month, fecha.day)
    return fecha


def leer_historial(page, lotes: int = 15, hasta_fecha: date | None = None, visible: bool = True) -> list[dict]:
    # un request de graphql ya hecho nos da el csrf que exige la API
    headers = capturar_csrf(page)

    hallados: dict[str, dict] = {}
    token: str | None = None

    def pedir(token_anterior: str | None) -> tuple[list[dict], str | None]:
        res = page.evaluate(
            """async (args) => {
                const { query, vars, headers } = args;
                try {
                    const r = await fetch('/graphql', { method: 'POST', credentials: 'include',
                        headers: { 'content-type': 'application/json', ...headers },
                        body: JSON.stringify({ operationName: 'Activities', variables: vars, query }) });
                    return await r.json();
                } catch (e) {
                    return { __error: String(e) };
                }
            }""",
            {
                "query": QUERY_ACTIVITIES,
                "vars": {
                    "includePast": True, "includeOngoing": False, "includeUpcoming": False,
                    "limit": 20, "nextPageToken": token_anterior,
                    "orderTypes": ["RIDES", "TRAVEL"], "profileType": "PERSONAL",
                },
                "headers": headers,
            },
        )
        past = ((res or {}).get("data") or {}).get("activities", {}).get("past") or {}
        return (past.get("activities") or []), past.get("nextPageToken")

    # la pagina debe estar cargada al menos una vez para tener el csrf
    if "riders.uber.com" not in page.url:
        page.goto("https://riders.uber.com/trips", wait_until="domcontentloaded")
        page.wait_for_timeout(5000)
    else:
        page.wait_for_timeout(1500)
    if not headers:
        # la primera llamada de la pagina puede no llegar a tiempo: recargar
        print("    (sin csrf a la vista, recargando para capturarlo)")
        page.goto("https://riders.uber.com/trips", wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
        headers = capturar_csrf(page, esperar_ms=7000)

    for _ in range(lotes):
        acts, nuevo_token = pedir(token)
        if not acts and token is None:
            # el primer golpe con el token que cargo la pagina puede ser
            # rechazado (csrf viejo): recargar pide uno nuevo y reintentar
            if visible:
                print("    (lote inicial vacio; recargando para refrescar el csrf)")
                page.goto("https://riders.uber.com/trips", wait_until="domcontentloaded")
                page.wait_for_timeout(3000)
                nuevos = capturar_csrf(page, esperar_ms=7000)
                if nuevos:
                    headers = nuevos
                    acts, nuevo_token = pedir(token)
        if not acts:
            if token is None:
                print("    (sigue vacio; revisa sesion/permisos)")
            break
        for act in acts:
            uuid = act.get("uuid")
            if not uuid or uuid in hallados:
                continue
            if "Cancelado" in (act.get("description") or ""):
                continue
            fecha = fecha_de_subtitle(act.get("subtitle") or "")
            if not fecha:
                continue
            hallados[uuid] = {
                "uuid": uuid, "fecha": fecha,
                "monto": re.sub(r"MXN", "", act.get("description") or "").strip(),
                "titulo": act.get("title") or "",
            }
        fechas = [v["fecha"] for v in hallados.values()]
        if hasta_fecha is not None and fechas and min(fechas) <= hasta_fecha:
            break
        if not nuevo_token or nuevo_token == token:
            break
        token = nuevo_token

    return sorted(hallados.values(), key=lambda v: v["fecha"], reverse=True)


def capturar_csrf(page, esperar_ms: int = 6000) -> dict:
    """captura los headers que la propia app manda en graphql (incluye csrf).
    Si la pagina no ha echo llamadas todavia, hace un reload para provocar la
    primera; si ya hay una en vuelo (esperar_ms grande), basta con esperar."""
    headers: dict = {}

    def cap_req(req):
        if "graphql" in req.url and req.method == "POST" and not headers:
            for k, v in (req.all_headers() or {}).items():
                if k.lower() in ("csrf-token", "x-csrf-token", "authorization"):
                    headers[k] = v

    page.on("request", cap_req)
    if not headers:
        # sin llamadas a la vista: forzarlas con un reload barato
        page.reload(wait_until="domcontentloaded")
    page.wait_for_timeout(esperar_ms)
    page.remove_listener("request", cap_req)
    return headers


def llamar_invoice_files(page, uuid: str, headers: dict) -> dict | None:
    """GetInvoiceFiles para un viaje via el fetch de la pagina"""
    try:
        res = page.evaluate(
            """async (args) => {
                const { uuid, headers, q } = args;
                const body = JSON.stringify({
                    operationName: 'GetInvoiceFiles',
                    variables: { tripUUID: uuid },
                    query: q
                });
                try {
                    const r = await fetch('/graphql', { method: 'POST', credentials: 'include',
                        headers: { 'content-type': 'application/json', ...headers }, body });
                    return await r.json();
                } catch (e) {
                    return { __error: String(e) };
                }
            }""",
            {"uuid": uuid, "headers": headers, "q": QUERY_JS},
        )
        if res is None or "data" not in res:
            print(f"    api dijo: {str(res)[:150]}")
            return None
        files = res.get("data", {}).get("invoiceFiles") or {}
        return files
    except Exception as exc:  # noqa: BLE001
        print(f"    exception en evaluate: {exc}")
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Descarga facturas de Uber automaticamente.")
    parser.add_argument("--dias", help="lista corta de dias: '15,16,17' (mes/ano por defecto)")
    parser.add_argument("--desde", help="rango: fecha inicial")
    parser.add_argument("--hasta", help="rango: fecha final")
    parser.add_argument("--salida", default="uber_recibos")
    parser.add_argument("--listar", action="store_true")
    parser.add_argument("--max", type=int, default=20)
    parser.add_argument("--lotes", type=int, default=15)
    parser.add_argument("--visible", action="store_true",
                        help="fuerza la ventana visible (por defecto va oculta)")
    args = parser.parse_args()

    # inicializar antes del if: en modo lista el nombre del ZIP usa
    # dias_objetivo, y si args.dias no viniera definido revienta
    dias_objetivo: list[date] | None = None
    desde: date = date.today()
    hasta: date = date.today()
    if args.dias:
        # modo lista: '15,16,17' -> fechas puntuales
        dias_objetivo = parse_dias_lista(args.dias)
        desde, hasta = dias_objetivo[0], dias_objetivo[-1]
    elif args.desde and args.hasta:
        desde = parse_date(args.desde)
        hasta = parse_date(args.hasta)
        # dia/mes sin ano: si el 'hasta' queda antes que el 'desde' es porque
        # el rango cruza ano nuevo (ej. 20/12 a 03/01)
        if hasta < desde and desde.year == hasta.year:
            hasta = hasta.replace(year=hasta.year + 1)
        if hasta < desde:
            raise SystemExit("--hasta no puede ser anterior a --desde.")
        dias_objetivo = None  # rango continuo
    else:
        raise SystemExit("Usa --dias '15,16,17' o --desde y --hasta.")

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise SystemExit("Falta playwright:  pip install playwright  y  python -m playwright install chromium")

    salida = Path(args.salida).resolve()
    salida.mkdir(parents=True, exist_ok=True)

    perfil = str(Path.home() / ".uber_viaticos_perfil")
    # primera pasada: ventana oculta; si Uber pide iniciar sesion, se
    # relanza visible para que el usuario pueda hacerlo (la sesion queda
    # guardada y las proximas corridas vuelven a ir ocultas)
    for visible in ([True] if args.visible else [False, True]):
        if visible:
            print("Abriendo la ventana de Uber para iniciar sesion...")
        else:
            print("Ventana oculta (la sesion guardada se reutiliza).")
        with sync_playwright() as pw:
            ctx = pw.chromium.launch_persistent_context(
                user_data_dir=perfil,
                headless=not visible,
                viewport={"width": 1400, "height": 950},
                accept_downloads=True,
            )
            try:
                return _ejecutar_descarga(ctx, pw, args, visible)
            except SesionRequerida:
                ctx.close()
                if visible:
                    raise SystemExit("No se detecto la sesion. Vuelve a intentar.") from None
                print("Uber pide verificar tu sesion; paso a mostrar la ventana.\n")
                continue
    raise SystemExit("No se detecto la sesion.")


class SesionRequerida(Exception):
    pass


def _ejecutar_descarga(ctx, pw, args, visible: bool) -> int:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        # el primer golpe de graphql de la pagina sale con un token de csrf
        # que Uber puede rechazar en headless; se recarga para forzar uno
        # nuevo (esperar_sesion lo hace de todas formas)
        page.goto("https://riders.uber.com/trips", wait_until="domcontentloaded")
        page.wait_for_timeout(5000)
        url = page.url.lower()
        if "login" in url or "signin" in url or "auth" in url:
            if not visible:
                raise SesionRequerida()
            print("=" * 62)
            print("INICIA SESION EN LA VENTANA DE UBER QUE SE ABRIO.")
            print("Tienes 5 minutos. La sesion queda guardada para la proxima.")
            print("=" * 62)
            deadline = time.time() + 300
            while time.time() < deadline:
                page.wait_for_timeout(2000)
                if "/trips" in page.url and "login" not in page.url.lower():
                    print("Sesion detectada.\n")
                    page.wait_for_timeout(3000)
                    break
            else:
                raise SystemExit("No se detecto la sesion. Vuelve a intentar.")
        else:
            print("Sesion guardada reutilizada.\n")

        return _descargar(ctx, page, args, visible=visible)


def _descargar(ctx, page, args, visible: bool) -> int:
    # recalcula las fechas objetivo igual que main()
    if args.dias:
        dias_objetivo = parse_dias_lista(args.dias)
        desde, hasta = dias_objetivo[0], dias_objetivo[-1]
    else:
        desde, hasta = parse_date(args.desde), parse_date(args.hasta)
        if hasta < desde and desde.year == hasta.year:
            hasta = hasta.replace(year=hasta.year + 1)
        dias_objetivo = None

    salida = Path(args.salida).resolve()
    salida.mkdir(parents=True, exist_ok=True)

    # en modo lista solo interesa el dia mas viejo pedido: se deja de
    # bajar paquetes en cuanto el historial alcance esa fecha
    tope = min(dias_objetivo) if dias_objetivo else desde
    print(f"Leyendo historial por API (hasta {args.lotes} lotes, parando en {tope.isoformat()})...")
    viajes = leer_historial(page, lotes=args.lotes, hasta_fecha=tope, visible=visible)
    if not viajes and visible is False:
        # headless + graphql vacio: casi siempre es que Uber quiere
        # sesion/verificacion visible; se reintenta con ventana abierta
        ctx.close()
        raise SesionRequerida()
    if dias_objetivo is not None:
        rango = [v for v in viajes if v["fecha"] in dias_objetivo]
        print(f"Historial: {len(viajes)} viajes leidos, {len(rango)} en los dias pedidos.")
    else:
        rango = [v for v in viajes if desde <= v["fecha"] <= hasta]
        print(f"Historial: {len(viajes)} viajes leidos, {len(rango)} en el rango {desde} a {hasta}.")

    if not rango:
        if not viajes:
            print("No pude leer el historial de Uber (revisa la sesion e intenta de nuevo).")
        else:
            # decir que dias si hay, para no dejar al usuario adivinando
            recientes = sorted({v["fecha"] for v in viajes}, reverse=True)[:8]
            lista = ", ".join(d.strftime("%d/%m") for d in recientes)
            print(f"No hay viajes esos dias. Los dias mas recientes de tu historial son: {lista}.")
        return 1

    if args.listar:
        for v in rango:
            print(f"  {v['fecha'].isoformat()}  {v['monto']} MXN  {v['titulo'][:40]}")
        return 0

    # en modo lista, avisar que dias pedidos no tienen NINGUN viaje:
    # el silencio de antes hacia pensar que si se bajo algo
    if dias_objetivo:
        fechas_con_viaje = {v["fecha"] for v in rango}
        vacios = [d for d in dias_objetivo if d not in fechas_con_viaje]
        if vacios:
            lista = ", ".join(d.strftime("%d/%m") for d in vacios)
            print(f"Sin viajes de Uber esos dias: {lista}.")

    headers = capturar_csrf(page)
    if not any("csrf" in k.lower() for k in headers):
        print("AVISO: no capture el csrf; los llamadas pueden fallar.")

    guardados: list[Path] = []
    indice_por_fecha: dict[date, int] = {}
    for v in rango[: args.max]:
        dia = v["fecha"]
        files = llamar_invoice_files(page, v["uuid"], headers)
        urls = [f.get("downloadURL") for f in (files or {}).get("files", []) if f.get("downloadURL")]
        pdf = next((u for u in urls if ".pdf" in u), None)
        if not pdf:
            print(f"--- {dia.isoformat()} {v['monto']} MXN ({v['titulo'][:30]}): sin factura fiscal")
            continue
        indice_por_fecha[dia] = indice_por_fecha.get(dia, 0) + 1
        n = indice_por_fecha[dia]
        print(f"\n--- {dia.isoformat()} viaje {n}: {v['monto']} MXN ({v['titulo'][:30]}) ---")
        try:
            resp = ctx.request.get(pdf, max_redirects=5)
            if resp.ok:
                destino = salida / f"{dia.isoformat()}-uber-factura-{n}.pdf"
                destino.write_bytes(resp.body())
                guardados.append(destino)
                print(f"    guardado: {destino.name} ({len(resp.body()) // 1024} KB)")
            else:
                print(f"    la descarga respondio {resp.status}")
        except Exception as exc:  # noqa: BLE001
            print(f"    fallo la descarga: {exc}")

    if not guardados:
        print("\nNo se descargo ninguna factura.")
        return 1

    nombre_zip = (
        f"uber_{'_'.join(d.isoformat() for d in dias_objetivo)}.zip"
        if dias_objetivo and len(dias_objetivo) <= 4
        else f"uber_{desde.isoformat()}_{hasta.isoformat()}.zip"
    )
    zip_path = salida / nombre_zip
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for pdf in guardados:
            zf.write(pdf, pdf.name)

    print(f"\n{len(guardados)} factura(s) descargada(s).")
    print(f"ZIP listo: {zip_path}")
    print("En la app: boton 'Importar facturas Uber' > eliges ese ZIP.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
