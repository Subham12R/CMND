import unittest

from odessus.egress_policy import (
    EgressAllowlist,
    EgressAllowlistError,
    EgressDestination,
)


class EgressDestinationTests(unittest.TestCase):
    def test_normalizes_hostnames_and_deduplicates_values(self):
        policy = EgressAllowlist.from_values(
            ["API.Example.com:443", "api.example.com:443"]
        )

        self.assertEqual(policy.values, ("api.example.com:443",))

    def test_accepts_bracketed_ipv6_with_port(self):
        destination = EgressDestination.parse("[2001:db8::1]:443")

        self.assertEqual(destination.host, "2001:db8::1")
        self.assertEqual(destination.port, 443)
        self.assertEqual(destination.value, "[2001:db8::1]:443")

    def test_rejects_wildcards_schemes_paths_and_invalid_ports(self):
        for value in (
            "*.example.com:443",
            "https://example.com:443",
            "example.com/path:443",
            "example.com:0",
            "example.com:65536",
            "example.com",
        ):
            with self.subTest(value=value):
                with self.assertRaises(EgressAllowlistError):
                    EgressDestination.parse(value)

    def test_csv_empty_value_is_an_empty_allowlist(self):
        self.assertEqual(EgressAllowlist.from_csv(None).values, ())
        self.assertEqual(EgressAllowlist.from_csv("").values, ())

    def test_csv_malformed_entry_is_not_silently_ignored(self):
        with self.assertRaises(EgressAllowlistError):
            EgressAllowlist.from_csv("api.example.com:443,not-a-destination")


if __name__ == "__main__":
    unittest.main()
