import { createBridge } from './bridge';
import { Workbench } from './pages/Workbench';
import './styles.css';

// Pages listed here are rendered by React; every other page stays on the
// classic modules until it is migrated.
window.ErpReact = createBridge({
  'office-work': Workbench,
});
document.dispatchEvent(new CustomEvent('erp-react:ready'));
