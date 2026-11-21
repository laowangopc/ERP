import { createBridge } from './bridge';
import { BusinessDocuments } from './pages/BusinessDocuments';
import { Inventory } from './pages/Inventory';
import { Workbench } from './pages/Workbench';
import './styles.css';

// Pages listed here are rendered by React; every other page stays on the
// classic modules until it is migrated.
window.ErpReact = createBridge({
  'office-work': Workbench,
  'office-inventory': Inventory,
  // Mounted inside #business-body for the generic document tabs of office_business.js.
  'office-business-documents': BusinessDocuments,
});
document.dispatchEvent(new CustomEvent('erp-react:ready'));
