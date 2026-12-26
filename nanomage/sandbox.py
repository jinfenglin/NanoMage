"""Small deterministic GUI fixture. No operating-system input is sent."""

from PIL import Image, ImageDraw


class PreviewSandbox:
    button = (220, 120, 420, 200)

    def __init__(self):
        self.opened = False

    def __call__(self):
        image = Image.new("RGB", (640, 320), "#18212c")
        draw = ImageDraw.Draw(image)
        draw.text((32, 32), "Export complete", fill="white", font_size=26)
        draw.rounded_rectangle(self.button, radius=8, fill="#186040" if self.opened else "#2452a3")
        draw.text(
            (320, 160),
            "Preview open" if self.opened else "Open preview",
            fill="white",
            font_size=20,
            anchor="mm",
        )
        return image, dict(source="sandbox", window_id=1, pid=0, bounds=[0, 0, 640, 320])

    def focused(self):
        return True

    def dispatch(self, command, send):
        if command["op"] != "click":
            raise ValueError("The preview fixture accepts clicks only")
        x, y = command["point"]
        left, top, right, bottom = self.button
        if left <= x <= right and top <= y <= bottom:
            send(lambda: setattr(self, "opened", True))
