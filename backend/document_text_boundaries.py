import re

SENTENCE_END = re.compile(r"""[.!?…]+["'”’»)]*(?=\s|$)""")
LIST_PREFIX = r"[^\S\r\n]*(?:[-*+•◦●○▪‣–—]|\d{1,3}[.)]|\(\d{1,3}\))[^\S\r\n]+"
LIST_START = re.compile(LIST_PREFIX)
PARAGRAPH_BREAK = re.compile(r"\r?\n(?:[^\S\r\n]*\r?\n)+")
