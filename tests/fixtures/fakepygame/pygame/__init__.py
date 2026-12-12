"""A tiny stand-in for pygame (tests only): events, display, key state, image.save, Rect, Clock."""
import time as _time

QUIT, KEYDOWN, KEYUP = 256, 768, 769
K_UP, K_DOWN, K_LEFT, K_RIGHT, K_SPACE, K_RETURN, K_ESCAPE = 1073741906, 1073741905, 1073741904, 1073741903, 32, 13, 27
K_p, K_r, K_w, K_a, K_s, K_d = 112, 114, 119, 97, 115, 100


def init():
    return (6, 0)


def quit():
    pass


class Rect(tuple):
    def __new__(cls, x, y, w, h):
        return super().__new__(cls, (x, y, w, h))


class _Surface:
    def __init__(self, size):
        self.size = size

    def fill(self, *a, **k):
        pass

    def blit(self, *a, **k):
        pass


class _Event:
    class Event:
        def __init__(self, type, **attrs):
            self.type = type
            self.__dict__.update(attrs)

    @staticmethod
    def get(*a, **k):
        return []


class _Display:
    surface = None

    def set_mode(self, size, *a, **k):
        _Display.surface = _Surface(size)
        return _Display.surface

    def set_caption(self, *a):
        pass

    def get_surface(self):
        return _Display.surface

    def flip(self):
        pass

    def update(self, *a):
        pass


class _Key:
    @staticmethod
    def get_pressed():
        return [0] * 2048


class _Image:
    @staticmethod
    def save(surface, path):
        with open(path, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n")


class _Draw:
    @staticmethod
    def rect(*a, **k):
        pass


class _Time:
    class Clock:
        def tick(self, fps=60):
            _time.sleep(1 / max(1, fps))
            return 1000 // max(1, fps)


event, display, key, image, draw, time = _Event(), _Display(), _Key(), _Image(), _Draw(), _Time()
