"""Shared response JSON contract; reject ambiguity instead of repairing output.

Callers keep their transport byte/time limits and domain schemas. This decoder
only accepts finite, UTF-8-representable JSON without duplicate decoded keys.
"""
import json
import math

MAX_DEPTH=64


def _unique(pairs):
    value={}
    for key,item in pairs:
        if key in value:raise ValueError('Duplicate JSON field.')
        value[key]=item
    return value


def _constant(_):raise ValueError('Nonfinite JSON value.')


def _float(raw):
    value=float(raw)
    if not math.isfinite(value):raise ValueError('Nonfinite JSON number.')
    return value


def loads(raw):
    """Decode or raise a redacted ValueError; no fences, coercion or defaults."""
    try:
        if isinstance(raw,(bytes,bytearray)):raw=bytes(raw).decode('utf-8',errors='strict')
        if not isinstance(raw,str):raise ValueError('JSON text required.')
        value=json.loads(raw,object_pairs_hook=_unique,parse_constant=_constant,parse_float=_float)
        pending=[(value,0)]
        while pending:
            item,depth=pending.pop()
            if depth>MAX_DEPTH:raise ValueError('JSON nesting exceeds the supported boundary.')
            if isinstance(item,str):item.encode('utf-8',errors='strict')
            elif isinstance(item,dict):
                for key,child in item.items():
                    key.encode('utf-8',errors='strict');pending.append((child,depth+1))
            elif isinstance(item,list):pending.extend((child,depth+1) for child in item)
        return value
    except (ValueError,UnicodeError,RecursionError,OverflowError):
        raise ValueError('JSON response failed structural validation.') from None
