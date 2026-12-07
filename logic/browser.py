"""Selenium Firefox engine with light stealth."""

import os
import re
import sys
import time
import shutil
import platform

from urllib.parse import urljoin, quote

try:
    from bs4 import BeautifulSoup
except Exception:  # pragma: no cover
    BeautifulSoup = None

try:
    from selenium import webdriver
    from selenium.webdriver.firefox.options import Options as FirefoxOptions
    from selenium.webdriver.firefox.service import Service as FirefoxService
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC
    HAVE_SELENIUM = True
except Exception:  # pragma: no cover
    HAVE_SELENIUM = False

from .http import _grab_downloaded_pdf
from .system import discover_firefox, jitter, random_int
from .doi import is_active_challenge

class FirefoxEngine:
    """A deliberately-minimal Selenium Firefox wrapper with light stealth.

    Used as Tier 2: reopened with a fresh profile per paper, spoofs the
    webdriver marker and runs a few human-like page moves before extracting
    the PDF link. Purely optional; degrades to lib-free if missing.
    """

    def __init__(self, config, identity):
        """Hold config + the identity whose UA/locale the driver should spoof."""
        self.config = config
        self.identity = identity
        self.driver = None

    def _options(self, extra_prefs=None, headless=None):
        """Build the FirefoxOptions: headless/viewport, the spoofed UA + locale,
        stealth (dom.webdriver.enabled off), the user's real profile copy (for
        inherited cookies) — never the live, locked profile."""
        opt = FirefoxOptions()
        if headless if headless is not None else self.config.get("selenium_headless", True):
            opt.add_argument("-headless")
        firefox = self.config.get("firefox_path") or discover_firefox()
        if firefox:
            opt.binary_location = firefox
        ua = self.identity.ua if self.identity else None
        if ua:
            opt.set_preference("general.useragent.override", ua)
        # ---- Cloudflare-proofing -----------------------------------------
        # The single most-read automation flag; with dom.webdriver.enabled off,
        # navigator.webdriver reports false in every frame (challenge frames too).
        opt.set_preference("dom.webdriver.enabled", False)
        # A lean-but-human profile profile: NO image blocking / autoplay kill /
        # low retry caps — those are fingerprint tells and break CF's own
        # challenge resource loading.
        opt.set_preference("intl.accept_languages", (self.identity.locale if self.identity else None) or "en-US,en;q=0.9")
        opt.set_preference("browser.startup.blankWindow", True)
        opt.set_preference("app.update.auto", False)
        # Realistic headless viewport so challenge scripts don't see a toy window.
        if "--headless" in (opt.arguments if hasattr(opt, "arguments") else []) or \
                headless if headless is not None else self.config.get("selenium_headless", True):
            opt.add_argument("-width=1600")
            opt.add_argument("-height=1000")
        if extra_prefs:
            for k, v in extra_prefs.items():
                opt.set_preference(k, v)
        # Real-profile reuse: point Selenium at the user's actual Firefox
        # profile so the automated session inherits its cookies (notably
        # Cloudflare clearance for one-click-passed challenges), signed-in
        # state, history and extensions — the closest thing to "mimic the
        # user". Selenium copies the directory, so the live profile stays
        # untouched, and our prefs override what it applies afterwards.
        prof = self.config.get("firefox_profile") or ""
        if prof:
            prof = os.path.expanduser(prof)
            if os.path.isdir(prof):
                try:
                    from selenium.webdriver.firefox.options import FirefoxProfile
                    opt.profile = FirefoxProfile(prof)
                except Exception:
                    # Robust fallback: sanitized copy (never the live profile,
                    # which is locked and would make Firefox exit immediately).
                    copy = os.path.join(tempfile.mkdtemp(prefix="pfprofile_"), "copy")
                    shutil.copytree(
                        prof, copy,
                        ignore=shutil.ignore_patterns("parent.lock", "lock", ".parentlock",
                                                      "cache2", "Cache", "startupCache",
                                                      "crashes", "datareporting",
                                                      "saved-telemetry-pings", "minidumps"))
                    opt.add_argument(f"-profile {copy}")
            else:
                self._profile_warn = f"firefox_profile not found: {prof}"
        return opt

    def start(self, extra_prefs=None, headless=None):
        """Launch the headless/spoofed Firefox instance and apply viewport +
        fingerprint spoofing. Requires Selenium to be installed."""
        if not HAVE_SELENIUM:
            raise RuntimeError("Selenium is not installed.")
        getattr(self, "_profile_warn", None) and print(
            f"[engine] {self._profile_warn} — continuing without a real profile.", file=sys.stderr)
        opt = self._options(extra_prefs, headless=headless)
        # Explicit config driver wins; otherwise let Selenium Manager auto-match
        # the correct geckodriver for the installed Firefox (avoids stale-PATH
        # version mismatches).
        svc = None
        gd = self.config.get("geckodriver_path") or ""
        if gd and os.path.exists(gd):
            svc = FirefoxService(executable_path=gd)
        try:
            self.driver = webdriver.Firefox(service=svc, options=opt)
        except Exception:
            self.driver = webdriver.Firefox(options=opt)
        try:
            self.driver.set_window_size(1440, 900)
        except Exception:
            pass
        try:
            self.driver.execute_script("""
                Object.defineProperty(window, 'outerWidth',  {get: () => 1440});
                Object.defineProperty(window, 'outerHeight', {get: () => 900});
                Object.defineProperty(window, 'screenX',     {get: () => 0});
                Object.defineProperty(window, 'screenY',     {get: () => 40});
                Object.defineProperty(window, 'devicePixelRatio', {get: () => 1});
            """)
        except Exception:
            pass
        try:
            self.driver.execute_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
            )
        except Exception:
            pass
        return self.driver

    def humanise(self):
        """Small, realistic page behaviour so the browser doesn't look like a robot."""
        try:
            h = 780 + random_int(0, 220)
            w = 1280 + random_int(0, 400)
            self.driver.set_window_size(w, h)
        except Exception:
            pass
        try:
            self.driver.execute_script("window.scrollTo(0, %d);" % random_int(50, 600))
            time.sleep(jitter(0.6))
        except Exception:
            pass

    def resolve_pdf_url(self, url, wait_seconds=10):
        """Open *url*, humanise a little, return (pdf_url_or_None, captcha_bool, page_text).

        If Sci-Hub (or a friend) displays its "are you a robot?" challenge, the
        page has a single button labelled "No" — clicking it submits the form and
        leads to the paper. We click it automatically before extracting the PDF.
        """
        self.start()
        try:
            self.driver.get(url)
            time.sleep(jitter(wait_seconds))
            self.humanise()
            self._solve_sci_hub_challenge()
            source = self.driver.page_source or ""
            pdf = self._extract_pdf_link(source)
            if not pdf and self.driver.current_url.lower().endswith(".pdf"):
                pdf = self.driver.current_url
            captcha = False if pdf else (
                is_active_challenge(source) or is_active_challenge(self.driver.current_url))
            return pdf, captcha, source
        finally:
            self.close()

    def _find_no_button(self):
        """Locate the challenge's 'No' (confirm I'm not a robot) button."""
        from selenium.webdriver.common.by import By as _By
        cands = [
            "//div[contains(@onclick,'check')]",
            "//div[@class='answer']",
            "//div[translate(normalize-space(.),'NO','no')='no'][@onclick]",
            "//button[@type='submit' and translate(normalize-space(.),'NO','no')='no']",
            "//input[@type='submit'][translate(@value,'NO','no')='no']",
            "//input[@type='button'][translate(@value,'NO','no')='no']",
            "//button[translate(normalize-space(.),'NO','no')='no']",
            "//a[translate(normalize-space(.),'NO','no')='no']",
            "//span[translate(normalize-space(.),'NO','no')='no']",
            "//div[translate(normalize-space(.),'NO','no')='no']",
            "//input[@value='No']", "//input[@name='no']",
            "//*[@id='no']", "//*[@name='no']",
            "//button[contains(translate(normalize-space(.),'NO','no'),'not a robot')]",
            "//button[contains(translate(normalize-space(.),'NO','no'),'human')]",
        ]
        for x in cands:
            try:
                for el in self.driver.find_elements(_By.XPATH, x):
                    try:
                        if el.is_displayed() and el.is_enabled():
                            return el
                    except Exception:
                        continue
            except Exception:
                continue
        return None

    def _solve_sci_hub_challenge(self):
        """Click the 'No' button on Sci-Hub's robot challenge until page clears.

        Sci-Hub's "Are you a robot?" page runs ALTCHA: clicking the "No" cell
        triggers a proof-of-work verify() and the page then reloads to the paper.
        """
        for _ in range(6):
            source = self.driver.page_source or ""
            if not is_active_challenge(source):
                return
            btn = self._find_no_button()
            if btn is None:
                return
            try:
                self.humanise()
                btn.click()
                # proof-of-work can take a few seconds before the page reloads
                time.sleep(jitter(3.5))
            except Exception:
                return

    def _extract_pdf_link(self, page_source):
        """Find the first PDF link (a/iframe/embed/object) in a page, making
        relative/protocol-relative URLs absolute against the current page."""
        if not page_source:
            return None
        if BeautifulSoup is None:
            urls = re.findall(r'(https?://[^\s"\'<>]+?\.pdf[^\s"\'<>]*)', page_source)
            return urls[0] if urls else None
        soup = BeautifulSoup(page_source, "html.parser")
        for tag in soup.find_all(["a", "iframe", "embed", "object"]):
            src = tag.get("href") or tag.get("src") or tag.get("data")
            if src and ".pdf" in src.lower():
                if src.startswith("//"):
                    src = "https:" + src
                elif src.startswith("/"):
                    src = urljoin(self.driver.current_url, src)
                return src
        iframe = soup.find("iframe", {"src": True})
        if iframe:
            src = iframe["src"]
            if src.startswith("//"):
                src = "https:" + src
            elif src.startswith("/"):
                src = urljoin(self.driver.current_url, src)
            return src
        return None

    def oa_pdf_via_browser(self, article_url, dest, headless=None, timeout=100):
        """ScienceDirect OA "View PDF" trick in a single browser session.

        Mimics a human: warm the session on SD's own homepage (same-site
        cookies), load the article, let Cloudflare resolve (with a multi-round
        away-and-back bounce to coax a fresh challenge when the first one
        stalls), find the "View PDF. Opens in a new window." element, click it,
        wait for the new window/tab to open and settle on the pdfft endpoint,
        and let Firefox's download prefs capture the PDF straight into the
        download folder. Returns (ok, detail).
        """
        dldir = os.path.dirname(os.path.abspath(dest)) or "."
        os.makedirs(dldir, exist_ok=True)
        prefs = {
            "browser.download.folderList": 2,
            "browser.download.dir": dldir,
            "browser.helperApps.neverAsk.saveToDisk": "application/pdf,application/octet-stream",
            "pdfjs.disabled": True,
            "browser.download.manager.showWhenStarting": False,
            "browser.download.manager.closeWhenDone": True,
        }
        from selenium.webdriver.common.by import By as _By
        before = set(os.listdir(dldir))
        self.start(extra_prefs=prefs, headless=headless)
        try:
            # Warm the session on SD's own (unchallenged) homepage so the
            # browser arrives at the article with a standing cookie and a
            # "normal navigation" signal instead of a cold deep-link.
            try:
                self.driver.get("https://www.sciencedirect.com/")
                time.sleep(jitter(2.0))
                self.driver.execute_script("window.scrollTo(0, 200)")
                time.sleep(jitter(1.0))
            except Exception:
                pass
            self.driver.set_window_size(1440 + random_int(0, 80), 860 + random_int(0, 40))

            # Multi-round bounce: each failed challenge may yield on a fresh
            # load, so bounce away-and-back instead of simply refreshing.
            cf_ok = False
            for _round in range(3):
                try:
                    self.driver.get(article_url)
                except Exception:
                    continue
                if self._wait_out_cloudflare(wait_seconds=32):
                    cf_ok = True
                    break
                # Bounce away so the next navigation re-issues a brand-new
                # challenge instead of hitting a sticky one.
                try:
                    self.driver.get("about:blank")
                    time.sleep(jitter(1.5))
                except Exception:
                    break
            if not cf_ok:
                return False, "Cloudflare challenge did not clear (3 rounds)"
            try:
                time.sleep(jitter(3))
                self.humanise()
            except Exception:
                pass

            el = self._find_view_pdf(_By)
            if el is None:
                # New layout without a matched element: craft the same pdfft
                # URL straight from the article PII.
                pii = self._pii_from_url()
                if pii:
                    pdf = (f"https://www.sciencedirect.com/science/article/pii/{pii}/"
                           "pdfft?isDTMRedir=true&download=true")
                    try:
                        self.driver.get(pdf)
                    except Exception:
                        return False, "could not open pdfft endpoint"
                    return self._finish_pdf_tab(dldir, before, dest, timeout,
                                                "pdfft endpoint", _By)
                return False, "no View PDF element on article page"

            href = None
            try:
                href = (el.get_attribute("href") or "").strip()
            except Exception:
                href = None
            if href and href.lower().startswith("javascript"):
                href = None
            tag = "View PDF endpoint" if href else "View PDF click"
            handles_before = None
            try:
                handles_before = set(self.driver.window_handles)
            except Exception:
                handles_before = None

            try:
                self.driver.execute_script("arguments[0].click();", el)
            except Exception:
                try:
                    el.click()
                except Exception:
                    return False, "could not click View PDF"

            # The button promises "Open in a new window": give the tab time to
            # appear, then switch to it and wait for it to settle on the pdf.
            new_handles = set()
            if handles_before is not None:
                dl = time.monotonic() + 10
                while time.monotonic() < dl:
                    try:
                        now = set(self.driver.window_handles)
                        new_handles = now - handles_before
                        if new_handles:
                            break
                    except Exception:
                        pass
                    time.sleep(1)

            # Firefox may already have captured the file from the click.
            ok, detail = _grab_downloaded_pdf(dldir, before, dest, timeout, tag)
            if ok:
                return True, detail

            if new_handles:
                try:
                    self.driver.switch_to.window(list(new_handles)[0])
                except Exception:
                    pass
                # Let the new tab finish: re-clear Cloudflare there, wait for a
                # pdfft/.pdf URL and a complete load.
                dl = time.monotonic() + 25
                while time.monotonic() < dl:
                    try:
                        title = self.driver.title or ""
                        if "just a moment" in title.lower():
                            self._wait_out_cloudflare(wait_seconds=20)
                        url = self.driver.current_url or ""
                        state = (self.driver.execute_script("return document.readyState") or "")
                    except Exception:
                        url, state = "", ""
                    if ("pdfft" in url or url.lower().endswith(".pdf")) and state == "complete":
                        break
                    time.sleep(1)

            ok, detail = _grab_downloaded_pdf(dldir, before, dest, timeout, tag)
            if ok:
                return True, detail

            # Last resort: drive the (still CFD-cleared) session at the PDF URL
            # so the download pref fires in the current tab.
            try:
                url = self.driver.current_url or ""
                if url and not url.lower().startswith("about:"):
                    self.driver.get(url)
            except Exception:
                pass
            ok, detail = _grab_downloaded_pdf(dldir, before, dest, timeout, "pdfft direct")
            return (True, detail) if ok else (False, detail)
        except Exception as e:
            return False, str(e)
        finally:
            self.close()

    def _pii_from_url(self):
        """Extract the article PII (the /pii/xxxx token) from the current URL,
        used to rebuild ScienceDirect's pdfft download endpoint by hand."""
        try:
            m = re.search(r"/pii/([^/?#]+)", self.driver.current_url or "")
            return m.group(1) if m else None
        except Exception:
            return None

    def _find_ieee_pdf_button(self, _By):
        """Locate IEEE Xplore's 'Download PDF' control on an article page."""
        cands = [
            "//a[contains(@href,'ielx7') or contains(@href,'stampPDF') or contains(@href,'/document/')]",
            "//a[contains(@aria-label,'PDF') or contains(@title,'PDF') or contains(@data-element-name,'pdf')]",
            "//button[contains(@aria-label,'PDF') or contains(@title,'PDF') or contains(@data-element-name,'pdf')]",
            "//a[contains(translate(normalize-space(.),'PDF','pdf'),'download pdf')]",
            "//button[contains(translate(normalize-space(.),'PDF','pdf'),'download pdf')]",
            "//*[contains(@id,'download')][contains(translate(normalize-space(.),'PDF','pdf'),'pdf')]",
        ]
        for x in cands:
            try:
                els = self.driver.find_elements(_By.XPATH, x)
            except Exception:
                continue
            for e in els:
                try:
                    if e.is_displayed():
                        return e
                except Exception:
                    continue
        return None

    def ieee_pdf_via_browser(self, article_url, dest, headless=None, timeout=90, hint_pdf=None):
        """IEEE 'Download PDF' for an OA article, inside a real Firefox session.

        IEEE Xplore serves OA PDFs freely but its ielx7 endpoints answer HTTP
        bots with an HTML interstitial ('not a pdf'). A real browser session
        (same-site cookies, JS, fingerprint) gets the file. Warm on the IEEE
        homepage, then either drive straight at a known ielx7 file (hint_pdf)
        or open the article and click its Download-PDF control; Firefox's
        download prefs capture the file into dest's folder. (ok, detail).
        """
        dldir = os.path.dirname(os.path.abspath(dest)) or "."
        os.makedirs(dldir, exist_ok=True)
        prefs = {
            "browser.download.folderList": 2,
            "browser.download.dir": dldir,
            "browser.helperApps.neverAsk.saveToDisk": "application/pdf,application/octet-stream",
            "pdfjs.disabled": True,
            "browser.download.manager.showWhenStarting": False,
            "browser.download.manager.closeWhenDone": True,
        }
        from selenium.webdriver.common.by import By as _By
        before = set(os.listdir(dldir))
        self.start(extra_prefs=prefs, headless=headless)
        try:
            # Warm on IEEE's own homepage: same-site cookies + a normal first
            # navigation instead of a cold deep-link to the PDF.
            try:
                self.driver.get("https://ieeexplore.ieee.org/")
                time.sleep(jitter(2.0))
                self.driver.execute_script("window.scrollTo(0, 120)")
                time.sleep(jitter(0.8))
            except Exception:
                pass
            if hint_pdf:
                try:
                    self.driver.get(hint_pdf)
                except Exception:
                    pass
                ok, detail = _grab_downloaded_pdf(dldir, before, dest, timeout, "IEEE PDF direct")
                if ok:
                    return True, detail
                # If the direct hit bounced to an HTML interstitial, keep the
                # session and pivot to the article page in the same browser.
            try:
                self.driver.get(article_url)
            except Exception:
                return False, "could not open IEEE article"
            time.sleep(jitter(4))
            self.humanise()

            # IEEE injects the live PDF path server-side as "pdfPath" (free
            # OA items also flag "isFreeDocument":true). Prefer it over DOM
            # poking: drive the browser straight at the real /iel7 pdf.
            src = ""
            try:
                src = self.driver.page_source or ""
            except Exception:
                src = ""
            m = re.search(r'"pdfPath"\s*:\s*"([^"]+)"', src)
            if m:
                pdf = m.group(1)
                if pdf.startswith("/"):
                    pdf = "https://ieeexplore.ieee.org" + pdf
                try:
                    self.driver.get(pdf)
                except Exception:
                    pdf = None
                if pdf:
                    ok, detail = _grab_downloaded_pdf(dldir, before, dest, timeout, "IEEE pdfPath")
                    if ok:
                        return True, detail

            err = None
            el = self._find_ieee_pdf_button(_By)
            if el is None:
                err = "no Download PDF control on IEEE page"
                # Fallback: any visible link straight to an ielx7 file.
                pdf_href = None
                try:
                    for cand in self.driver.find_elements(_By.XPATH, "//a[contains(@href,'ielx7')]"):
                        h = (cand.get_attribute("href") or "").strip()
                        if h:
                            pdf_href = h
                            break
                except Exception:
                    pass
                if pdf_href:
                    try:
                        self.driver.get(pdf_href)
                    except Exception:
                        pass
                    ok, detail = _grab_downloaded_pdf(dldir, before, dest, timeout, "IEEE PDF href")
                    return (True, detail) if ok else (False, detail)
                return False, err
            handles_before = set()
            try:
                handles_before = set(self.driver.window_handles)
            except Exception:
                pass
            try:
                self.driver.execute_script("arguments[0].click();", el)
            except Exception:
                try:
                    el.click()
                except Exception:
                    return False, "could not click Download PDF"
            ok, detail = _grab_downloaded_pdf(dldir, before, dest, timeout, "IEEE Download PDF")
            if ok:
                return True, detail
            try:
                handles = set(self.driver.window_handles)
                if handles != handles_before:
                    self.driver.switch_to.window(list(handles - handles_before)[0])
                    dl = time.monotonic() + 15
                    while time.monotonic() < dl:
                        try:
                            u = (self.driver.current_url or "").lower()
                            st = (self.driver.execute_script("return document.readyState") or "")
                        except Exception:
                            u, st = "", ""
                        if u.endswith(".pdf") and st == "complete":
                            break
                        time.sleep(1)
            except Exception:
                pass
            ok, detail = _grab_downloaded_pdf(dldir, before, dest, timeout, "IEEE PDF tab")
            if ok:
                return True, detail
            # Last resort for free/OA documents: IEEE's own "Download PDF"
            # endpoint answers a browser with a real file download.
            m_arn = re.search(r"/document/(\d+)", self.driver.current_url or "")
            if m_arn:
                dl_url = f"https://ieeexplore.ieee.org/document/{m_arn.group(1)}/downloads"
                try:
                    self.driver.get(dl_url)
                except Exception:
                    pass
                ok, detail = _grab_downloaded_pdf(dldir, before, dest, timeout, "IEEE downloads endpoint")
                if ok:
                    return True, detail
            return False, (err or detail.replace(": timed out", "") or "no IEEE PDF obtained")
        except Exception as e:
            return False, str(e)
        finally:
            self.close()

    def oa_pdf_via_generic(self, article_url, dest, headless=None, timeout=90, hint=None):
        """Generic OA 'open article, follow the PDF link' fallback.

        For OA papers hosted somewhere other than ScienceDirect/IEEE where the
        HTTP client could not produce a file (JS-glued pages, login-wall-free
        repositories like EPFL infoscience, etc.): open the article (or a known
        OA landing page passed as *hint*) in Firefox, wait out any challenge,
        extract the first PDF link, and let the download prefs capture it.
        Returns (ok, detail).
        """
        dldir = os.path.dirname(os.path.abspath(dest)) or "."
        os.makedirs(dldir, exist_ok=True)
        prefs = {
            "browser.download.folderList": 2,
            "browser.download.dir": dldir,
            "browser.helperApps.neverAsk.saveToDisk": "application/pdf,application/octet-stream",
            "pdfjs.disabled": True,
            "browser.download.manager.showWhenStarting": False,
            "browser.download.manager.closeWhenDone": True,
        }
        before = set(os.listdir(dldir))
        self.start(extra_prefs=prefs, headless=headless)
        try:
            targets = [url for url in (hint, article_url) if url]
            for target in targets:
                try:
                    self.driver.get(target)
                except Exception:
                    continue
                time.sleep(jitter(3))
                self.humanise()
                try:
                    title = self.driver.title or ""
                except Exception:
                    title = ""
                if "just a moment" in title.lower() or is_active_challenge(self.driver.page_source or ""):
                    self._wait_out_cloudflare(wait_seconds=20)
                try:
                    src = self.driver.page_source or ""
                except Exception:
                    src = ""
                pdf = self._extract_pdf_link(src)
                if not pdf:
                    try:
                        cur = self.driver.current_url or ""
                        if cur.lower().endswith(".pdf"):
                            pdf = cur
                    except Exception:
                        pass
                if not pdf:
                    continue
                try:
                    self.driver.get(pdf)
                except Exception:
                    pass
                ok, detail = _grab_downloaded_pdf(dldir, before, dest, timeout, "OA generic PDF")
                if ok:
                    return True, detail
                break
            return False, "no OA PDF link found on any page"
        except Exception as e:
            return False, str(e)
        finally:
            self.close()

    def _find_view_pdf(self, _By):
        """Locate ScienceDirect's 'View PDF' element across its old/new layouts."""
        cands = [
            "//a[contains(@title,'View PDF')]",
            "//button[contains(@title,'View PDF')]",
            "//*[contains(@data-track-action,'view-pdf') or contains(@data-track-action,'view_pdf') or contains(@data-track-action,'viewpdf')]",
            "//a[contains(translate(normalize-space(.),'VIEWPDF','viewpdf'),'view pdf')]",
            "//button[contains(translate(normalize-space(.),'VIEWPDF','viewpdf'),'view pdf')]",
            "//*[contains(@aria-label,'View PDF')]",
        ]
        for x in cands:
            try:
                els = self.driver.find_elements(_By.XPATH, x)
            except Exception:
                continue
            for e in els:
                try:
                    if e.is_displayed():
                        return e
                except Exception:
                    continue
        return None

    def _wait_out_cloudflare(self, wait_seconds=40):
        """Sit on SD's 'Just a moment…' until it auto-resolves (or reload).

        Cloudflare's managed challenge usually clears itself for a real-looking
        browser; a mid-way reload nudges the ones that stall. Returns True when
        the interstitial is gone.
        """
        deadline = time.monotonic() + wait_seconds
        reloaded = False
        while time.monotonic() < deadline:
            time.sleep(2)
            try:
                title = self.driver.title or ""
            except Exception:
                title = ""
            if "just a moment" not in title.lower():
                return True
            try:
                src = self.driver.page_source or ""
            except Exception:
                src = ""
            if "challenge-platform" in src and "cf_chl" in src:
                from selenium.webdriver.common.by import By as _By
                ticked = None
                try:
                    ticks = self.driver.find_elements(_By.XPATH,
                        "//*[contains(@class,'challenge')]//input[contains(@type,'checkbox')]")
                    for t in ticks:
                        if t.is_displayed():
                            ticked = t
                            break
                except Exception:
                    ticked = None
                if ticked is not None:
                    try:
                        self.driver.execute_script("arguments[0].click();", ticked)
                        time.sleep(3)
                    except Exception:
                        pass
                    if "just a moment" not in (self.driver.title or "").lower():
                        return True
            if not reloaded and (time.monotonic() >= deadline - 12):
                try:
                    self.driver.refresh()
                except Exception:
                    pass
                reloaded = True
        return False

    def _finish_pdf_tab(self, dldir, before, dest, timeout, tag, _By):
        """Wait for the pdf tab to settle, then grab the downloaded file."""
        dl = time.monotonic() + 25
        while time.monotonic() < dl:
            try:
                title = self.driver.title or ""
                if "just a moment" in title.lower():
                    self._wait_out_cloudflare(wait_seconds=20)
                url = self.driver.current_url or ""
                state = (self.driver.execute_script("return document.readyState") or "")
            except Exception:
                url, state = "", ""
            if ("pdfft" in url or url.lower().endswith(".pdf")) and state == "complete":
                break
            time.sleep(1)
        return _grab_downloaded_pdf(dldir, before, dest, timeout, tag)

    def close(self):
        """Quit the driver (idempotent) and drop our reference to it."""
        try:
            if self.driver:
                self.driver.quit()
        except Exception:
            pass
        self.driver = None


__all__ = ['FirefoxEngine']