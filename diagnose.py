"""Temporär: Seiten der fehlenden Betreiber im Browser laden und Links/Preise zeigen."""
import asyncio, csv, re
from urllib.parse import urlsplit, unquote
from playwright.async_api import async_playwright
from germangrid import acquire as a
rows = [r for r in csv.DictReader(open("data/fehlend-2027.csv", encoding="utf-8"))
        if r["page"] and "abgelehnt" not in r["reason"]]
WANT = re.compile(r"2027|preisbl|entgelt|nne|netznutz|netzzugang|ver(ö|oe)ffentlich", re.I)

async def load(ctx, url):
    page = await ctx.new_page()
    try:
        r = await page.goto(url, timeout=30000, wait_until="domcontentloaded")
        await page.wait_for_timeout(3500)
        links = []
        for f in page.frames:
            try: links += await f.evaluate("[...document.querySelectorAll('a[href],[data-href],[data-url],iframe[src],embed[src],object[data]')].map(e=>[e.href||e.dataset.href||e.dataset.url||e.src||e.data||'',(e.innerText||e.title||'').trim().slice(0,90)])")
            except Exception: pass
        text = await page.evaluate("document.body.innerText")
        return r.status if r else 0, page.url, links, text
    except Exception as e:
        return str(e).split("\n")[0][:90], url, [], ""
    finally:
        await page.close()

async def one(browser, sem, r):
    async with sem:
        ctx = await browser.new_context(locale="de-DE", ignore_https_errors=False)
        out = [f"## {r['operator_id']} {r['operator']} | {r['reason'][:45]}"]
        host = urlsplit(r["page"]).netloc.removeprefix("www.")
        root = f"https://{urlsplit(r['page']).netloc}/"
        queue, seen, shown = [r["page"]], {r["page"]}, set()
        for n in range(7):
            if not queue: break
            url = queue.pop(0)
            status, final, links, text = await load(ctx, url)
            t = " ".join(text.split())
            out.append(f"  SEITE {status} {len(links)}L {len(t)}Z {final[:140]}")
            hit = re.search(r"leistungspreis", t, re.I)
            if hit and "2027" in t and len(re.findall(r"\d,\d\d", t)) > 8:
                out.append(f"    PREISE IM TEXT: {t[max(0, hit.start()-250):hit.start()+450]}")
            nxt = []
            for l, x in links:
                l = l.split("#")[0]
                if not l.startswith("http") or l in shown or not WANT.search(unquote(l) + " " + x): continue
                shown.add(l)
                if "2027" in unquote(l) + x or re.search(r"\.pdf|download", l, re.I):
                    out.append(f"    LINK {a.score(l, x, 2027, url)} {' '.join(x.split())[:70]!r} {unquote(l)[:200]}")
                elif host in urlsplit(l).netloc and l not in seen and a.relevance(l, x):
                    seen.add(l); nxt.append((a.relevance(l, x), l))
            queue += [l for _, l in sorted(nxt, reverse=True)]
            if n == 0 and not links and root not in seen:
                seen.add(root); queue.append(root)
        await ctx.close()
        return "\n".join(o for o in out[:45])

async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch()
        sem = asyncio.Semaphore(8)
        async def safe(r):
            try: return await asyncio.wait_for(one(b, sem, r), 600)
            except Exception as e: return f"## {r['operator_id']} FEHLER {e!r}"
        for o in await asyncio.gather(*(safe(r) for r in rows)): print(o, flush=True)
asyncio.run(main())
