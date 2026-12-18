import unittest
from client import make_url


class ClientTest(unittest.TestCase):
    def test_query(self):
        self.assertEqual(make_url(), "https://example.org/?page=2")
