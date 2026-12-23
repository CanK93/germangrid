import unittest

from germangrid import acquire, peak


class PeakTest(unittest.TestCase):
    def test_rank(self):
        rank = lambda u, t="": peak.rank_link("https://n.de/" + u, t, 2027)
        self.assertEqual(rank("download/hochlastzeitfenster-2027/?wpdmdl=5903", "Download"), 16)
        self.assertEqual(rank("a/HLZF_2027.pdf"), 16)
        self.assertGreater(rank("x.pdf", "Hochlastzeitfenster 2027"), rank("y.pdf", "Hochlastzeitfenster 2026"))
        self.assertEqual(rank("Preisblatt_2027.pdf"), 0)
        self.assertGreater(rank("atypische-netznutzung"), 0)

    def test_embedded(self):
        html = '<script>x="{\\"href\\":\\"https://n.de/HLZF_2027.pdf\\"}"; y="\\/d\\/HLF 2027.pdf"</script>'
        self.assertEqual(peak.embedded(html, "https://n.de/a/"), ["https://n.de/HLZF_2027.pdf", "https://n.de/d/HLF 2027.pdf"])

    def test_next_year(self):
        self.assertEqual(peak.next_year("https://n.de/2025/10/HLZF-2026.pdf", 2027),
                         ["https://n.de/2026/10/HLZF-2027.pdf", "https://n.de/2025/10/HLZF-2027.pdf"])
        self.assertEqual(peak.next_year("https://n.de/2026/hlzf.pdf", 2027), [])

    def test_find_follows_menu_and_reads_page(self):
        site = {"https://n.de/netz": '<a href="/netzentgelte">Netzentgelte</a>',
                "https://n.de/netzentgelte": '<a href="/f/hlf-2027.pdf">HLF 2027</a><p>Hochlastzeitfenster</p><p>08:00 bis 10:00</p>'}
        fetch, acquire.fetch = acquire.fetch, lambda http, url, **k: acquire.Response("ok", 200, site[url].encode(), url=url)
        self.addCleanup(setattr, acquire, "fetch", fetch)
        files, inline, states, _ = peak.find(None, ["https://n.de/netz"], 2027)
        self.assertEqual(files, [("https://n.de/f/hlf-2027.pdf", "HLF 2027", 16)])
        self.assertEqual([u for u, _ in inline], ["https://n.de/netzentgelte"])

    def test_link_beside_heading(self):
        html = '<p>Veröffentlichung Hochlastzeitfenster 2027</p><a href="/file/a.pdf">Herunterladen</a><p>Hochlastzeitfenster 2026</p><a href="/file/b.pdf">Herunterladen</a>'
        self.assertEqual(list(peak.beside(html, "https://n.de/x", 2027)), ["https://n.de/file/a.pdf"])


if __name__ == "__main__":
    unittest.main()
