import os, unittest
ROOT = os.path.join(os.path.dirname(__file__), "..")
class Scaffold(unittest.TestCase):
    def test_contract_exists(self):
        self.assertTrue(os.path.exists(os.path.join(ROOT, "CONTRACT.md")))
    def test_license_mit(self):
        with open(os.path.join(ROOT, "LICENSE")) as f:
            self.assertIn("MIT", f.read())
if __name__ == "__main__":
    unittest.main()
