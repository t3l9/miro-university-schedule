"""XML-compatible strings and pixel-based wrapping using bundled font metrics."""
from functools import lru_cache
from pathlib import Path
import unicodedata

from PIL import ImageFont
from pydantic import BaseModel, ConfigDict, field_validator


def xml_character(character):
    n = ord(character)
    return n in (9,10,13) or 0x20 <= n <= 0xD7FF or 0xE000 <= n <= 0xFFFD or 0x10000 <= n <= 0x10FFFF


def require_xml_text(value):
    if any(not xml_character(character) for character in value):
        raise ValueError('Текст содержит символ, недопустимый в XML/SVG. Удалите управляющие символы.')
    return value


def xml_text(value):
    # Defensive rendering of old snapshots; never change the persisted source.
    return ''.join(character if xml_character(character) else '\ufffd' for character in str(value))


class ExportTextModel(BaseModel):
    model_config = ConfigDict(extra='forbid',str_strip_whitespace=True)

    @field_validator('*',mode='before')
    @classmethod
    def compatible_text(cls,value):
        return require_xml_text(value) if isinstance(value,str) else value


@lru_cache(maxsize=32)
def font(size, bold=False):
    path = Path(__file__).parent/'static'/'fonts'/('onest-600.ttf' if bold else 'onest-400.ttf')
    return ImageFont.truetype(str(path),size)


def measure(value,size,bold=False):
    return float(font(size,bold).getlength(xml_text(value)))


def clusters(value):
    result = []
    for char in value:
        if result and (unicodedata.category(char).startswith('M') or char == '\u200d' or result[-1].endswith('\u200d')):
            result[-1] += char
        else:
            result.append(char)
    return result


def wrap(value,width,size,bold=False):
    """Keep paragraph breaks; split long words by display clusters, never truncate."""
    lines = []
    for paragraph in xml_text(value).replace('\r\n','\n').replace('\r','\n').split('\n'):
        current = ''
        for word in paragraph.split():
            candidate = (current+' '+word).lstrip()
            if measure(candidate,size,bold) <= width:
                current = candidate
                continue
            if current:
                lines.append(current)
                current = ''
            if measure(word,size,bold) <= width:
                current = word
                continue
            for cluster in clusters(word):
                if current and measure(current+cluster,size,bold) > width:
                    lines.append(current)
                    current = ''
                current += cluster
        lines.append(current)
    return lines


def line_metrics(value,size,bold=False):
    """Reserve ink above/below the baseline, including stacked combining marks."""
    import math
    _,top,_,bottom = font(size,bold).getbbox(xml_text(value),anchor='ls')
    baseline = max(size,-top)
    height = math.ceil(baseline+max(size*.3,bottom)+size*.2)
    return baseline,height
