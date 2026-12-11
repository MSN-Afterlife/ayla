import unittest

from PIL import Image

from bot.services.seasonal_tree_image import SIZE, render_tree


def example(scope, height):
    step = 2 if scope == "global" else 1
    return {
        "scope":scope, "height":height,
        "colors":{"topo":"aurora","meio":"rosa","base":"esmeralda"},
        "placements":[{"sku":(["neve","msn","estrela","presente","gato"])[(row+col)%5],
                       "row":row,"col":col} for row in range(height)
                      for col in range(row*step+1)],
    }


class ChristmasTreeImageTest(unittest.TestCase):
    def test_full_tree_snapshots_are_deterministic_and_small(self):
        for scope, height in [("personal",12),("global",30)]:
            with self.subTest(scope=scope):
                value = example(scope,height)
                drawing = render_tree(value)
                decoded = Image.open(drawing)
                decoded.load()
                self.assertEqual(decoded.size,(SIZE,SIZE))
                self.assertEqual(decoded.format,"PNG")
                self.assertLess(len(drawing.getbuffer()),500_000)
                original = drawing.getvalue()
                value["placements"].reverse()
                self.assertEqual(render_tree(value).getvalue(),original)
                value["placements"].clear()
                self.assertNotEqual(render_tree(value).getvalue(),original)

    def test_paint_changes_image_even_without_ornaments(self):
        value = example("personal",12)
        value["placements"].clear()
        before = render_tree(value).getvalue()
        value["colors"]["topo"] = "neve"
        self.assertNotEqual(render_tree(value).getvalue(),before)
