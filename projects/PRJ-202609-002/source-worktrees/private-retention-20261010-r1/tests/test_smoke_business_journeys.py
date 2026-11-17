"""Default release smoke must execute both business chains and fail closed."""
import ast
from datetime import date
import importlib
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

INTEGRATION=Path(__file__).absolute().parents[1]
SCRIPT=INTEGRATION/'scripts/Smoke-Integration.py'

class SmokeBusinessJourneys(unittest.TestCase):
 def function(self):
  tree=ast.parse(SCRIPT.read_text(encoding='utf-8'))
  node=next((n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='extended_business_journeys'),None)
  self.assertIsNotNone(node,'Default packaged smoke lacks the extended business orchestrator')
  namespace=dict(date=date)
  exec(compile(ast.Module(body=[node],type_ignores=[]),str(SCRIPT),'exec'),namespace)
  return namespace['extended_business_journeys']

 def modules(self):
  if str(INTEGRATION) not in sys.path:sys.path.insert(0,str(INTEGRATION))
  return importlib.import_module('scripts.smoke_procurement'),importlib.import_module('scripts.smoke_bank')

 def test_default_entry_calls_after_native_finance_journey_without_optional_switch(self):
  tree=ast.parse(SCRIPT.read_text(encoding='utf-8'))
  smoke=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='smoke')
  calls={n.func.id:n for n in ast.walk(smoke) if isinstance(n,ast.Call) and isinstance(n.func,ast.Name)}
  self.assertIn('extended_business_journeys',calls,'Default full smoke must not omit actual procurement and bank chains')
  self.assertGreater(calls['extended_business_journeys'].lineno,calls['finance_journey'].lineno)
  parents={child:parent for parent in ast.walk(smoke) for child in ast.iter_child_nodes(parent)}
  node=calls['extended_business_journeys']
  while node in parents:
   node=parents[node]
   self.assertNotIsInstance(node,ast.If,'The two required chains cannot be behind a conditional opt-in')

 def test_both_chains_receive_same_explicit_client_output_and_date(self):
  run=self.function();procurement,bank=self.modules();client=object();out=Path('fictional-no-write');calls=[]
  def first(*args):calls.append(('procurement',args));return {'status':'PASS','proof':'first'}
  def second(*args):calls.append(('bank',args));return {'status':'PASS','proof':'second'}
  with patch.object(procurement,'procurement',first),patch.object(bank,'bank_journey',second):
   result=run(client,out,'2026-10-17')
  self.assertEqual(calls,[('procurement',(client,out,'2026-10-17')),('bank',(client,out,'2026-10-17'))])
  self.assertEqual(set(result),{'procurement','bank_reconciliation'})
  self.assertTrue(all(row['status']=='PASS' for row in result.values()))

 def test_first_exception_propagates_and_second_chain_is_not_executed(self):
  run=self.function();procurement,bank=self.modules()
  with patch.object(procurement,'procurement',side_effect=RuntimeError('synthetic business failure')),patch.object(bank,'bank_journey') as later:
   with self.assertRaisesRegex(RuntimeError,'synthetic business failure'):run(object(),Path('fictional-no-write'),'2026-10-17')
   later.assert_not_called()

 def test_explicit_nonpass_outcomes_do_not_become_overall_pass(self):
  run=self.function();procurement,bank=self.modules()
  for stage in ('procurement','bank'):
   with self.subTest(stage=stage):
    with patch.object(procurement,'procurement',return_value={'status':'FAIL' if stage=='procurement' else 'PASS'}),patch.object(bank,'bank_journey',return_value={'status':'FAIL' if stage=='bank' else 'PASS'}):
     with self.assertRaises(AssertionError):run(object(),Path('fictional-no-write'),'2026-10-17')

 def test_invalid_date_refused_before_any_business_request(self):
  run=self.function();procurement,bank=self.modules()
  with patch.object(procurement,'procurement') as first,patch.object(bank,'bank_journey') as second:
   with self.assertRaises((TypeError,ValueError)):run(object(),Path('fictional-no-write'),'not-a-date')
   first.assert_not_called();second.assert_not_called()

if __name__=='__main__':unittest.main()
