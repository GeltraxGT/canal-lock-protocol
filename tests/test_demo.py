"""Static checks for the Slice C demo (CONTRACT.md): files exist, zero
external resources, honest simulation label, burst control, tenant labels
in words, keyboard + reduced-motion support, loading state."""
import os
import re
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
WEB = os.path.join(ROOT, "web", "index.html")


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class DemoStatic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = read(WEB)

    def test_web_index_exists(self):
        self.assertTrue(os.path.exists(WEB))

    def test_root_redirects_to_web(self):
        self.assertIn("url=web/", read(os.path.join(ROOT, "index.html")))

    def test_no_external_resources(self):
        # No http(s) URLs, protocol-relative URLs, or external asset tags.
        self.assertNotRegex(self.html, r"https?://")
        self.assertNotRegex(self.html, r'(?:src|href)\s*=\s*["\']//')
        self.assertNotRegex(self.html, r"<link\b")
        self.assertNotRegex(self.html, r"<img\b")
        self.assertNotRegex(self.html, r"@import")
        self.assertNotRegex(self.html, r"url\(")

    def test_honest_simulation_label(self):
        self.assertIn("In-browser simulation", self.html)

    def test_burst_button(self):
        self.assertRegex(self.html, r'id="burst"[^>]*>[^<]*burst')

    def test_tenant_labels_in_words_not_colour_alone(self):
        for name in ("Alpha", "Beta", "Gamma"):
            self.assertIn("tenant " + name, self.html)
        # Shape glyphs accompany colour.
        for shape in ("▲", "●", "■"):
            self.assertIn(shape, self.html)

    def test_downstream_graph_compares_canal_and_token(self):
        self.assertIn('id="graph"', self.html)
        self.assertIn("token bucket", self.html.lower())
        self.assertIn("canal", self.html.lower())

    def test_counters_present(self):
        for cid in ("sTick", "sArrived", "sQueued", "sDeparted", "sCycles",
                    "sWater", "sPeakCanal", "sPeakToken"):
            self.assertIn('id="%s"' % cid, self.html)

    def test_loading_state(self):
        self.assertIn('id="loading"', self.html)
        self.assertIn("Loading simulation", self.html)

    def test_keyboard_and_reduced_motion(self):
        self.assertIn("prefers-reduced-motion", self.html)
        self.assertIn("keydown", self.html)
        self.assertIn(":focus-visible", self.html)

    def test_chamber_cross_section(self):
        for zone in ("Upstream queue", "Lock chamber", "Downstream"):
            self.assertIn(zone, self.html)


if __name__ == "__main__":
    unittest.main()
