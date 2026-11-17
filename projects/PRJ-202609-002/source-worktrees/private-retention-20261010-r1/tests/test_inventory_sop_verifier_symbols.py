"""Regression contract for the trusted internal AST-derived native verifier names."""
import ast
from pathlib import Path

from core import asset_inventory_workflow_verify as helper


def test_native_json_loader_symbol_is_available_to_sop_helper():
    assert callable(getattr(helper,'_inv_load',None)), 'Derived native JSON loader is missing at its declared symbol'
    assert helper._inv_load(b'{"synthetic":true}')=={'synthetic':True}


def test_every_native_prefixed_reference_has_a_defined_symbol():
    tree=ast.parse(Path(helper.__file__).read_text(encoding='utf-8'))
    names={node.id for node in ast.walk(tree) if isinstance(node,ast.Name) and isinstance(node.ctx,ast.Load) and node.id.startswith('_inv_')}
    missing=sorted(name for name in names if not hasattr(helper,name))
    assert not missing, 'Undefined derived native helper names: '+', '.join(missing)
