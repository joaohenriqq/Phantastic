"""Structured extraction from one screen: rows, prices, items, photos.

Everything runs on synthetic images and boxes, so no phone and no OCR model
are involved: the arithmetic of grouping rows, reading prices and finding a
photo block is what gets checked.
"""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

try:
    import cv2  # noqa: F401
    HAVE_CV = True
except Exception:                                    # pragma: no cover
    HAVE_CV = False

from phone_harness import screen_extract as sx  # noqa: E402
from phone_harness.driver import Frame                 # noqa: E402


def box(text, x, y, w=180, h=28):
    return {"text": text, "x": x, "y": y, "w": w, "h": h, "confidence": 1.0}


class Rows(unittest.TestCase):

    def test_boxes_on_one_line_become_one_row(self):
        rows = sx._rows([box("X-Bacon", 40, 100), box("R$ 24,90", 320, 101)])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["text"], "X-Bacon R$ 24,90")

    def test_boxes_far_apart_vertically_stay_apart(self):
        rows = sx._rows([box("X-Bacon", 40, 100), box("X-Salada", 40, 220)])
        self.assertEqual(len(rows), 2)

    def test_rows_come_out_top_to_bottom(self):
        rows = sx._rows([box("b", 40, 300), box("a", 40, 100), box("c", 40, 200)])
        self.assertEqual([r["text"] for r in rows], ["a", "c", "b"])


class Prices(unittest.TestCase):

    def test_brazilian_money_is_read(self):
        self.assertEqual(sx._money("R$ 24,90"), 24.9)
        self.assertEqual(sx._money("1.234,50"), 1234.5)
        self.assertEqual(sx._money("X-Tudo R$ 12,00"), 12.0)

    def test_a_plain_number_is_not_money_without_a_decimal(self):
        self.assertIsNone(sx._money("Combo 4 "))
        self.assertNone = None

    def test_rating_and_distance_are_noise(self):
        self.assertTrue(sx._is_noise("4,8"))
        self.assertTrue(sx._is_noise("(120)"))
        self.assertTrue(sx._is_noise("25-35 min"))
        self.assertFalse(sx._is_noise("X-Bacon"))


class Items(unittest.TestCase):

    def boxes_for_menu(self):
        return [
            box("LANCHES", 40, 40, 120),
            box("X-Bacon", 140, 100),
            box("R$ 24,90", 330, 100, 80),
            box("Pão, hambúrguer, bacon e queijo", 140, 130, 300, 22),
            box("X-Salada", 140, 220),
            box("R$ 19,90", 330, 220, 80),
            box("Pão, hambúrguer, alface e tomate", 140, 250, 300, 22),
        ]

    def test_each_product_is_one_item_with_its_price_and_description(self):
        rows = sx.read_rows(self.boxes_for_menu())
        items = sx.build_items(rows)
        self.assertEqual([i["name"] for i in items], ["X-Bacon", "X-Salada"])
        self.assertEqual([i["price"] for i in items], [24.9, 19.9])
        self.assertIn("bacon", items[0]["description"])
        self.assertIn("alface", items[1]["description"])

    def test_a_heading_resets_the_item(self):
        rows = sx.read_rows(self.boxes_for_menu() + [box("BEBIDAS", 40, 320, 100)])
        items = sx.build_items(rows)
        self.assertEqual(len(items), 2)

    def test_price_alone_on_its_own_row_attaches_to_the_open_item(self):
        rows = sx.read_rows([box("X-Bacon", 140, 100), box("R$ 24,90", 40, 132, 80)])
        items = sx.build_items(rows)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["price"], 24.9)


@unittest.skipUnless(HAVE_CV, "OpenCV is optional")
class Photos(unittest.TestCase):

    def canvas(self):
        img = np.full((600, 400, 3), 250, np.uint8)
        rng = np.random.default_rng(4)
        # two colourful noisy blocks, like product photos on a white list
        for y in (80, 330):
            img[y:y + 120, 250:370] = rng.integers(0, 255, (120, 120, 3), dtype=np.uint8)
        return img

    def test_photo_blocks_are_found_and_flat_background_is_not(self):
        img = self.canvas()
        pics = sx.find_photos(img)
        self.assertGreaterEqual(len(pics), 2)
        for p in pics[:2]:
            self.assertGreater(p["w"], 60)

    def test_photo_under_text_is_not_a_photo(self):
        img = self.canvas()
        boxes = [box("bloco", 250, 80, 120, 120)]          # covers the top block only
        pics = sx.find_photos(img, boxes)
        self.assertEqual(len(pics), 1)                     # the bottom one survives
        self.assertGreater(pics[0]["y"], 300)

    def test_item_gets_the_photo_beside_it(self):
        img = self.canvas()
        boxes = [box("X-Bacon", 30, 80), box("R$ 24,90", 30, 110, 80),
                 box("X-Salada", 30, 330), box("R$ 19,90", 30, 360, 80)]
        ex = sx.extract(Frame(img, {"x": 0, "y": 0, "w": 400, "h": 600}), text=boxes)
        self.assertTrue(all("photo" in it for it in ex["items"]))
        self.assertLess(ex["items"][0]["photo"]["y"], 300)
        self.assertGreater(ex["items"][1]["photo"]["y"], 300)


class Walk(unittest.TestCase):

    def test_two_screens_drop_the_repeated_item_and_stop_at_the_end(self):
        class Toy:
            """Hands out one frame per grab; text comes from the same index."""

            def __init__(self, frames, texts):
                self.frames, self.texts, self.i = frames, texts, 0

            def grab(self):
                return self.frames[min(self.i, len(self.frames) - 1)]

            def text(self, min_confidence=0.3):
                return self.texts[min(self.i, len(self.texts) - 1)]

        f = lambda: Frame(None, {"x": 0, "y": 0, "w": 400, "h": 600})
        frames = [f(), f(), f()]
        texts = [
            [box("X-Bacon", 30, 500), box("R$ 24,90", 300, 500, 80)],
            [box("X-Bacon", 30, 100), box("R$ 24,90", 300, 100, 80),
             box("X-Salada", 30, 300), box("R$ 19,90", 300, 300, 80)],
            [box("X-Bacon", 30, 100), box("R$ 24,90", 300, 100, 80),
             box("X-Salada", 30, 300), box("R$ 19,90", 300, 300, 80)],
        ]
        toy = Toy(frames, texts)
        scrolled = []

        def scroll(amount, frame):
            scrolled.append(amount)
            toy.i += 1

        res = sx.walk(toy, scroll, screens=5, photos=False, sleep=lambda s: None)
        self.assertEqual([i["name"] for i in res["items"]], ["X-Bacon", "X-Salada"])
        # one scroll moves to the second screen; the second only proves the
        # list stopped changing, and then the walk ends
        self.assertEqual(len(scrolled), 2)
        self.assertGreater(scrolled[0], 0)
        self.assertEqual(res["screens"], 3)




    def test_a_changing_clock_does_not_keep_the_walk_going(self):
        """The list ended; only noise (a rating, the clock) differs between
        the last two screens. The walk must stop, and a repeat spelled a
        little differently is still one item."""
        class Toy:
            def __init__(self, texts):
                self.texts, self.i = texts, 0

            def grab(self):
                return Frame(None, {"x": 0, "y": 0, "w": 400, "h": 600})

            def text(self, min_confidence=0.3):
                return self.texts[min(self.i, len(self.texts) - 1)]

        screen = [box("X-Bacon", 30, 100), box("R$ 24,90", 300, 100, 80)]
        toy = Toy([screen + [box("4,8", 30, 20, 40)],
                   [box("X bacon", 30, 100), box("R$ 24,90", 300, 100, 80),
                    box("4,9", 30, 20, 40)]] + [screen + [box("4,7", 30, 20, 40)]] * 5)

        def scroll(amount, frame):
            toy.i += 1

        res = sx.walk(toy, scroll, screens=8, photos=False, sleep=lambda s: None)
        self.assertEqual(len(res["items"]), 1)
        self.assertLess(res["screens"], 8)


class CompareStores(unittest.TestCase):
    """The same menu read from iFood and from 99Food, side by side."""

    def test_the_same_item_lines_up_across_stores(self):
        a = {"items": [{"name": "X-Bacon 200g", "price": 24.9},
                       {"name": "X-Salada", "price": 19.9}]}
        b = {"items": [{"name": "x bacon 200 g", "price": 22.0},
                       {"name": "X-Salada", "price": 19.9},
                       {"name": "Refrigerante Lata", "price": 6.0}]}
        out = sx.compare({"ifood": a, "99food": b})
        bacon = [i for i in out["items"] if i["key"] == "x bacon 200 g"][0]
        self.assertEqual(bacon["prices"], {"ifood": 24.9, "99food": 22.0})
        self.assertEqual(bacon["spread"], 2.9)
        self.assertEqual(bacon["cheapest"], 22.0)
        # an item only one store sells is not a comparison, it is a gap
        self.assertEqual(out["missing"]["ifood"], ["refrigerante lata"])

    def test_items_without_a_price_do_not_enter_the_table(self):
        a = {"items": [{"name": "X-Bacon", "price": None}]}
        self.assertEqual(sx.compare({"ifood": a})["items"], [])

    def test_merge_drops_repeats_from_two_walks_of_one_store(self):
        one = {"items": [{"name": "X-Bacon", "price": 24.9}], "photos": [{"x": 1}]}
        two = {"items": [{"name": "X-Bacon", "price": 24.9},
                         {"name": "X-Salada", "price": 19.9}], "photos": [{"x": 1}, {"x": 2}]}
        out = sx.merge(one, two)
        self.assertEqual(len(out["items"]), 2)
        self.assertEqual(len(out["photos"]), 2)


if __name__ == "__main__":
    unittest.main()
