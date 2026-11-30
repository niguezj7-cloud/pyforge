__version__ = "0.1.0"


def show(obj, title=None, bgr=True):
    """Show a picture (numpy/OpenCV array, PIL image, matplotlib figure, bytes or path) in the Preview tab."""
    from . import display
    display.show(obj, title=title, bgr=bgr)
