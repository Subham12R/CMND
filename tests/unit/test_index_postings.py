import random
import unittest

from odessus.index.postings import decode_postings, encode_postings


class PostingCodecTests(unittest.TestCase):
    def test_round_trip_sorts_and_deduplicates(self):
        self.assertEqual(decode_postings(encode_postings([5, 1, 300, 5, 1_000_000])), [1, 5, 300, 1_000_000])

    def test_empty_list(self):
        self.assertEqual(encode_postings([]), b"")
        self.assertEqual(decode_postings(b""), [])

    def test_dense_lists_use_one_byte_per_posting(self):
        self.assertEqual(len(encode_postings(range(1, 101))), 100)

    def test_random_round_trips(self):
        rng = random.Random(1)
        for _ in range(200):
            numbers = {rng.randint(0, 1 << 40) for _ in range(rng.randint(0, 50))}
            self.assertEqual(decode_postings(encode_postings(numbers)), sorted(numbers))

    def test_truncated_data_is_rejected(self):
        with self.assertRaises(ValueError):
            decode_postings(bytes([0x80]))

    def test_negative_numbers_are_rejected(self):
        with self.assertRaises(ValueError):
            encode_postings([-1])


if __name__ == "__main__":
    unittest.main()
