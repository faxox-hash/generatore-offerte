from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Optional

import re
import time
import traceback

from playwright.sync_api import BrowserContext, Frame, Page, Response, sync_playwright

# ============================================================
# AGENTE DOWNLOAD FATTURE - Zucchetti / Digital Hub
# Strategia: intercettare la response di rete di "Genera PDF"
# senza usare il viewer PDF del browser.
# ============================================================

BASE_DIR = Path(r"C:\DownloadFatture")
BOT_DIR = BASE_DIR / "BOT"
PDF_DIR = BASE_DIR / "PDF"
LOG_DIR = BASE_DIR / "LOG"
SCREEN_DIR = BASE_DIR / "SCREEN"
DEBUG_DIR = BASE_DIR / "DEBUG"

SITE_URL = "https://digitalhub4.zucchetti.it"
HEADLESS = False
WAIT_SHORT = 0.8
WAIT_MEDIUM = 1.8
WAIT_LONG = 4.0
POPUP_WAIT_MS = 25000
MAX_SELECT_RETRY = 3
MAX_INVOICE_RETRY = 2

for folder in [BASE_DIR, BOT_DIR, PDF_DIR, LOG_DIR, SCREEN_DIR, DEBUG_DIR]:
    folder.mkdir(parents=True, exist_ok=True)

TS = datetime.now().strftime("%Y%m%d_%H%M%S")
LOG_FILE = LOG_DIR / f"{TS}_download_giugno_2025.log"


# ============================================================
# UTILS / LOG
# ============================================================
def log(msg: str) -> None:
    print(msg)
    with LOG_FILE.open("a", encoding="utf-8") as fh:
        fh.write(msg + "\n")


def sanitize_filename(text: str) -> str:
    clean = re.sub(r'[\\/:*?"<>|]+', "_", text)
    clean = re.sub(r"\s+", " ", clean).strip()
    return clean[:120] if clean else "fattura"


def dump_page(page: Page, label: str) -> None:
    safe = re.sub(r"[^A-Za-z0-9_\-]", "_", label)
    try:
        (DEBUG_DIR / f"{TS}_{safe}.html").write_text(page.content(), encoding="utf-8")
    except Exception as exc:
        log(f"[dump] errore salvataggio html {label}: {exc}")
    try:
        title = ""
        try:
            title = page.title()
        except Exception:
            pass
        (DEBUG_DIR / f"{TS}_{safe}_info.txt").write_text(
            f"URL: {page.url}\nTitolo: {title}\n",
            encoding="utf-8",
        )
    except Exception as exc:
        log(f"[dump] errore salvataggio info {label}: {exc}")
    try:
        page.screenshot(path=str(SCREEN_DIR / f"{TS}_{safe}.png"), full_page=True)
    except Exception as exc:
        log(f"[dump] errore screenshot {label}: {exc}")


def wait_page_stable(page: Page, timeout_sec: int = 12) -> bool:
    end = time.time() + timeout_sec
    while time.time() < end:
        ok = True
        try:
            page.wait_for_load_state("domcontentloaded", timeout=2000)
        except Exception:
            ok = False
        try:
            _ = page.url
            _ = page.title()
        except Exception:
            ok = False
        if ok:
            return True
        time.sleep(0.4)
    return False


def save_pdf_bytes(pdf_bytes: bytes, invoice_id: str) -> Path:
    base_name = sanitize_filename(invoice_id)
    target = PDF_DIR / f"{base_name}.pdf"
    suffix = 1
    while target.exists():
        target = PDF_DIR / f"{base_name}_{suffix}.pdf"
        suffix += 1
    target.write_bytes(pdf_bytes)
    return target


def close_extra_pages(context: BrowserContext, keep_page: Page) -> None:
    for p in list(context.pages):
        if p != keep_page:
            try:
                p.close()
            except Exception:
                pass


# ============================================================
# FRAME / LISTA FATTURE
# ============================================================
def trova_frame_con_lista(page: Page) -> Optional[Frame]:
    best_frame: Optional[Frame] = None
    best_score = -1

    for frame in page.frames:
        try:
            text = frame.evaluate("() => (document.body ? document.body.innerText : '')") or ""
        except Exception:
            continue

        if not text.strip():
            continue

        score = 0
        if "IDENTIFICATIVO SDI" in text:
            score += 6
        if "COMMITTENTE" in text:
            score += 4
        if "CEDENTE" in text:
            score += 4
        if "Visualizza (semplificato)" in text:
            score += 7
        if "Fattura elettronica" in text:
            score += 3
        score += min(len(re.findall(r"\b\d{10}\b", text)), 50)

        if score > best_score:
            best_score = score
            best_frame = frame

    return best_frame


def estrai_fatture_visibili(frame: Frame) -> list[dict]:
    js = r"""
    () => {
      const txt = document.body ? document.body.innerText : "";
      const lines = txt.split("\n").map(x => x.trim()).filter(Boolean);
      const out = [];
      const seen = new Set();
      for (const line of lines) {
        const matches = line.match(/\b\d{10}\b/g);
        if (!matches) continue;
        for (const m of matches) {
          if (!seen.has(m)) {
            seen.add(m);
            out.push({id: m, text: line});
          }
        }
      }
      return out;
    }
    """
    try:
        rows = frame.evaluate(js)
        return rows if isinstance(rows, list) else []
    except Exception as exc:
        log(f"Errore estrazione fatture visibili: {exc}")
        return []


def seleziona_riga_fattura(frame: Frame, invoice_id: str) -> bool:
    selectors = [
        f"tr:has-text('{invoice_id}')",
        f"text={invoice_id}",
    ]

    for sel in selectors:
        try:
            loc = frame.locator(sel)
            if loc.count() == 0:
                continue
            loc.first.scroll_into_view_if_needed(timeout=3000)
            loc.first.click(timeout=5000)
            time.sleep(WAIT_SHORT)
            return True
        except Exception:
            continue

    return False


def apri_visualizza_semplificato(frame: Frame) -> bool:
    selectors = [
        "text='Visualizza (semplificato)'",
        "text=Visualizza (semplificato)",
        "text='Visualizza semplificato'",
        "text=Visualizza semplificato",
    ]

    for sel in selectors:
        try:
            loc = frame.locator(sel).first
            if loc.count() > 0 and loc.is_visible():
                loc.click(timeout=7000)
                time.sleep(WAIT_MEDIUM)
                return True
        except Exception:
            continue

    return False


# ============================================================
# PREVIEW / PDF
# ============================================================
def trova_frame_con_genera_pdf(page: Page) -> tuple[Optional[int], Optional[Frame]]:
    for idx, frame in enumerate(page.frames):
        try:
            content = frame.content()
            if "Genera PDF" in content:
                return idx, frame
        except Exception:
            continue
    return None, None


def click_genera_pdf(frame: Frame) -> str:
    selectors = [
        "a[title='Genera PDF']",
        "#dp04t_lblPrinthref",
        "text=Genera PDF",
    ]

    for sel in selectors:
        try:
            loc = frame.locator(sel).first
            if loc.count() > 0 and loc.is_visible():
                loc.click(timeout=7000)
                return sel
        except Exception:
            continue

    raise RuntimeError("Non trovo 'Genera PDF'")


def response_looks_like_pdf(resp: Response, body: bytes) -> bool:
    try:
        ctype = (resp.headers.get("content-type") or "").lower()
    except Exception:
        ctype = ""
    if "pdf" in ctype:
        return True
    if body[:4] == b"%PDF":
        return True
    return False


def salva_pdf_da_response(page: Page, frame: Frame, invoice_id: str) -> tuple[Optional[Page], Optional[Path]]:
    popup: Optional[Page] = None
    response: Optional[Response] = None

    def _is_pdf_response(resp: Response) -> bool:
        url = (resp.url or "").lower()
        return "gsftw_bprint_document" in url or "print_document" in url or url.endswith(".pdf")

    try:
        with page.expect_popup(timeout=POPUP_WAIT_MS) as popup_info:
            with page.expect_response(_is_pdf_response, timeout=POPUP_WAIT_MS) as resp_info:
                used_selector = click_genera_pdf(frame)
                log(f"Click su Genera PDF con selettore: {used_selector}")
            response = resp_info.value
        popup = popup_info.value
    except Exception as exc:
        log(f"⚠️ Intercettazione popup/response standard fallita: {exc}")
        # fallback: catturo solo la response senza popup (alcuni browser riusano tab corrente)
        try:
            with page.expect_response(_is_pdf_response, timeout=POPUP_WAIT_MS) as resp_info:
                used_selector = click_genera_pdf(frame)
                log(f"Fallback click Genera PDF con selettore: {used_selector}")
            response = resp_info.value
        except Exception as inner_exc:
            log(f"❌ Non riesco a intercettare la response PDF: {inner_exc}")
            return popup, None

    if popup:
        try:
            popup.wait_for_load_state("domcontentloaded", timeout=10000)
            log(f"Popup aperto: {popup.url}")
        except Exception:
            pass

    try:
        assert response is not None
        body = response.body()
        ctype = (response.headers.get("content-type") or "").lower()
        log(f"Response URL: {response.url}")
        log(f"Response content-type: {ctype}")
        log(f"Response size: {len(body)} bytes")

        if response_looks_like_pdf(response, body):
            saved = save_pdf_bytes(body, invoice_id)
            return popup, saved

        debug_base = DEBUG_DIR / f"{TS}_{sanitize_filename(invoice_id)}_response_body"
        if b"<html" in body[:2000].lower() or b"<!doctype html" in body[:2000].lower():
            (debug_base.with_suffix(".html")).write_bytes(body)
            log(f"⚠️ Response non PDF salvata come HTML: {debug_base.with_suffix('.html')}")
        else:
            (debug_base.with_suffix(".bin")).write_bytes(body)
            log(f"⚠️ Response non PDF salvata come BIN: {debug_base.with_suffix('.bin')}")

        return popup, None
    except Exception as exc:
        log(f"❌ Errore lettura response: {exc}")
        return popup, None


def chiudi_preview(page: Page) -> bool:
    selectors = [
        "text='Chiudi'",
        "text=Chiudi",
        "text='Close'",
        "text=Close",
        "button[aria-label='Close']",
        "[title='Chiudi']",
    ]

    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible():
                loc.click(timeout=3000)
                time.sleep(WAIT_SHORT)
                return True
        except Exception:
            continue

    try:
        page.keyboard.press("Escape")
        time.sleep(WAIT_SHORT)
        return True
    except Exception:
        return False


def cleanup_after_attempt(page: Page, context: BrowserContext) -> None:
    try:
        close_extra_pages(context, page)
    except Exception:
        pass

    try:
        page.bring_to_front()
    except Exception:
        pass

    try:
        chiudi_preview(page)
    except Exception:
        pass

    wait_page_stable(page, timeout_sec=8)
    time.sleep(WAIT_SHORT)


# ============================================================
# PROCESSING FATTURA
# ============================================================
def processa_fattura(page: Page, context: BrowserContext, invoice_id: str) -> tuple[bool, Optional[Path]]:
    log(f"\n=== FATTURA {invoice_id} ===")

    for attempt in range(1, MAX_INVOICE_RETRY + 1):
        log(f"Tentativo fattura {invoice_id}: {attempt}/{MAX_INVOICE_RETRY}")
        try:
            wait_page_stable(page, 8)
            lista_frame = trova_frame_con_lista(page)
            if not lista_frame:
                log("❌ Non trovo il frame con la lista fatture")
                dump_page(page, f"frame_lista_non_trovato_{invoice_id}_try_{attempt}")
                cleanup_after_attempt(page, context)
                continue

            selected = False
            for n_try in range(1, MAX_SELECT_RETRY + 1):
                if seleziona_riga_fattura(lista_frame, invoice_id):
                    selected = True
                    break
                log(f"Tentativo selezione riga {invoice_id} fallito ({n_try}/{MAX_SELECT_RETRY})")
                time.sleep(WAIT_SHORT)
                lista_frame = trova_frame_con_lista(page)
                if not lista_frame:
                    break

            if not selected:
                log(f"❌ Non riesco a selezionare la riga {invoice_id}")
                dump_page(page, f"row_not_selected_{invoice_id}_try_{attempt}")
                cleanup_after_attempt(page, context)
                continue

            if not apri_visualizza_semplificato(lista_frame):
                log(f"❌ Non trovo 'Visualizza (semplificato)' per {invoice_id}")
                dump_page(page, f"visualizza_semplificato_not_found_{invoice_id}_try_{attempt}")
                cleanup_after_attempt(page, context)
                continue

            time.sleep(WAIT_MEDIUM)
            dump_page(page, f"before_generate_pdf_{invoice_id}_try_{attempt}")

            frame_idx, pdf_frame = trova_frame_con_genera_pdf(page)
            if pdf_frame is None:
                log(f"❌ Non trovo il frame con 'Genera PDF' per {invoice_id}")
                dump_page(page, f"generate_pdf_not_found_{invoice_id}_try_{attempt}")
                cleanup_after_attempt(page, context)
                continue

            log(f"Frame 'Genera PDF' trovato: {frame_idx} | URL: {pdf_frame.url}")
            popup, saved_path = salva_pdf_da_response(page, pdf_frame, invoice_id)

            if popup:
                try:
                    popup.close()
                except Exception:
                    pass

            if saved_path is not None and saved_path.exists() and saved_path.stat().st_size > 0:
                log(f"✅ File salvato: {saved_path}")
                cleanup_after_attempt(page, context)
                return True, saved_path

            log(f"⚠️ Nessun PDF valido catturato per {invoice_id}")
            dump_page(page, f"no_pdf_captured_{invoice_id}_try_{attempt}")
            cleanup_after_attempt(page, context)

        except Exception as exc:
            log(f"❌ Errore inatteso su {invoice_id}: {exc}")
            dump_page(page, f"unexpected_error_{invoice_id}_try_{attempt}")
            cleanup_after_attempt(page, context)

    return False, None


# ============================================================
# MAIN
# ============================================================
def main() -> None:
    processed_ids: set[str] = set()
    failed_ids: set[str] = set()
    saved_paths: list[Path] = []
    page_num = 1

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=HEADLESS,
            downloads_path=str(PDF_DIR),
            args=["--start-maximized"],
        )
        context = browser.new_context(accept_downloads=True, no_viewport=True)
        page = context.new_page()
        page.goto(SITE_URL, wait_until="domcontentloaded")

        log("Fai TU il login manualmente.")
        log("Poi vai in: Fatturazione passiva -> ARCHIVIO -> mese desiderato")
        log("Assicurati che la lista fatture sia visibile.")
        input("Quando la lista è pronta, premi INVIO qui... ")

        while True:
            wait_page_stable(page, 10)
            dump_page(page, f"lista_prima_della_scansione_pagina_{page_num}")

            lista_frame = trova_frame_con_lista(page)
            if not lista_frame:
                log("❌ Non trovo il frame con la lista fatture.")
                dump_page(page, f"frame_lista_non_trovato_pagina_{page_num}")
                break

            fatture = estrai_fatture_visibili(lista_frame)
            candidati: list[str] = []
            seen: set[str] = set()
            for row in fatture:
                invoice_id = str(row.get("id", "")).strip()
                if invoice_id and invoice_id not in seen and invoice_id not in processed_ids and invoice_id not in failed_ids:
                    candidati.append(invoice_id)
                    seen.add(invoice_id)

            if not candidati:
                log(f"⚠️ Nessuna nuova fattura visibile trovata in pagina {page_num}.")
            else:
                log(f"Trovate {len(candidati)} fatture visibili da processare in pagina {page_num}: {candidati}")

            while True:
                wait_page_stable(page, 8)
                lista_frame = trova_frame_con_lista(page)
                if not lista_frame:
                    break

                next_id = None
                for row in estrai_fatture_visibili(lista_frame):
                    invoice_id = str(row.get("id", "")).strip()
                    if invoice_id and invoice_id not in processed_ids and invoice_id not in failed_ids:
                        next_id = invoice_id
                        break

                if not next_id:
                    break

                ok, saved_path = processa_fattura(page, context, next_id)
                if ok:
                    processed_ids.add(next_id)
                    if saved_path:
                        saved_paths.append(saved_path)
                else:
                    failed_ids.add(next_id)
                    log(f"❌ Fattura non scaricata: {next_id}")

            log(f"Pagina {page_num} completata.")
            scelta = input(
                "Vai TU alla pagina successiva o al mese successivo e poi digita [n]. "
                "Digita [f] per finire: "
            ).strip().lower()
            if scelta == "n":
                input("Quando la nuova pagina è pronta e visibile, premi INVIO... ")
                page_num += 1
                continue
            break

        dump_page(page, "fine_sessione")
        log(f"Totale PDF salvati: {len(saved_paths)}")
        if saved_paths:
            for path in saved_paths:
                log(f" - {path}")

        if failed_ids:
            log(f"Fatture non scaricate ({len(failed_ids)}): {sorted(failed_ids)}")

        context.close()
        browser.close()


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        log("Uscita richiesta dall'utente.")
    except Exception as exc:
        err_file = DEBUG_DIR / f"{TS}_fatal_error.txt"
        err_file.write_text(str(exc) + "\n\n" + traceback.format_exc(), encoding="utf-8")
        print(f"Errore salvato in: {err_file}")
        raise
