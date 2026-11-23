import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ApiError, getAccessCatalog, listEmployees, listPrincipals, listRoles, saveRole,
  type AccessCatalog, type CatalogResource, type EmployeeRef, type FieldMode, type Grant, type Principal, type Role, type RoleData, type ScopeType,
} from '../lib/api';

const EMPTY: RoleData = { code: '', name: '', enabled: true, grants: [], members: { actors: [], employees: [] } };
const message = (error: unknown) => (error instanceof ApiError ? error.message : '角色资料暂不可读取，请刷新重试。');

export function newGrant(resource: CatalogResource): Grant {
  return { resource: resource.key, actions: resource.actions.filter((a) => a === 'MENU' || a === 'READ'),
    scope: { type: 'ALL', values: [] }, fields: { '*': 'READ' } };
}

/** Human summary of one grant, e.g. “员工档案：查看、修改 · 指定部门（研发中心） · 字段：全部只读，身份证号脱敏”. */
export function describeGrant(grant: Grant, catalog: AccessCatalog) {
  const resource = catalog.resources.find((r) => r.key === grant.resource);
  const actions = grant.actions.filter((a) => a !== 'MENU').map((a) => catalog.actions[a] ?? a).join('、') || '仅菜单';
  const scope = catalog.scopes[grant.scope.type] + (grant.scope.values.length ? '（' + grant.scope.values.join('、') + '）' : '');
  const fieldLabel = (key: string) => resource?.fields.find((f) => f.key === key)?.label ?? key;
  const fields = Object.entries(grant.fields).map(([key, mode]) => (key === '*' ? '全部' : fieldLabel(key)) + catalog.field_modes[mode]);
  return `${resource?.label ?? grant.resource}：${actions} · ${scope}${resource?.fields.length ? ' · 字段：' + fields.join('，') : ''}`;
}

function GrantEditor({ grant, catalog, departments, employees, onChange, onRemove }: {
  grant: Grant; catalog: AccessCatalog; departments: string[]; employees: EmployeeRef[];
  onChange: (grant: Grant) => void; onRemove: () => void;
}) {
  const resource = catalog.resources.find((r) => r.key === grant.resource)!;
  const [showFields, setShowFields] = useState(false);
  const toggle = (action: string) => onChange({ ...grant, actions: grant.actions.includes(action)
    ? grant.actions.filter((a) => a !== action) : [...grant.actions, action] });
  const setScope = (type: ScopeType) => onChange({ ...grant, scope: { type, values: [] } });
  const toggleValue = (value: string) => onChange({ ...grant, scope: { ...grant.scope, values: grant.scope.values.includes(value)
    ? grant.scope.values.filter((v) => v !== value) : [...grant.scope.values, value] } });
  const setField = (key: string, mode: FieldMode | '') => {
    const fields = { ...grant.fields };
    if (mode) fields[key] = mode; else delete fields[key];
    onChange({ ...grant, fields });
  };
  const scopeChoices = (resource.employee_scoped ? Object.keys(catalog.scopes) : ['ALL']) as ScopeType[];

  return (
    <fieldset className="access-grant">
      <legend>{resource.label}</legend>
      <div className="access-grant-row">
        <span className="access-grant-label">动作</span>
        <div className="access-chips">
          {resource.actions.map((action) => (
            <label key={action} className="access-chip">
              <input type="checkbox" checked={grant.actions.includes(action)} onChange={() => toggle(action)} />
              {catalog.actions[action] ?? action}
            </label>
          ))}
        </div>
      </div>
      <div className="access-grant-row">
        <span className="access-grant-label">数据范围</span>
        <select aria-label={resource.label + '数据范围'} value={grant.scope.type} onChange={(e) => setScope(e.target.value as ScopeType)}>
          {scopeChoices.map((type) => <option key={type} value={type}>{catalog.scopes[type]}</option>)}
        </select>
        {grant.scope.type === 'DEPARTMENT' && (
          <div className="access-chips">
            {departments.length === 0 && <span className="muted">员工资料中还没有部门。</span>}
            {departments.map((d) => (
              <label key={d} className="access-chip"><input type="checkbox" checked={grant.scope.values.includes(d)} onChange={() => toggleValue(d)} />{d}</label>
            ))}
          </div>
        )}
        {grant.scope.type === 'EMPLOYEE' && (
          <div className="access-chips access-chips-scroll">
            {employees.map((e) => (
              <label key={e.id} className="access-chip">
                <input type="checkbox" checked={grant.scope.values.includes(e.id)} onChange={() => toggleValue(e.id)} />{e.data.name} · {e.data.code}
              </label>
            ))}
          </div>
        )}
        {grant.scope.type === 'PROJECT' && (
          <input aria-label="项目名称" placeholder="项目名称，多个用顿号分隔" value={grant.scope.values.join('、')}
            onChange={(e) => onChange({ ...grant, scope: { ...grant.scope, values: e.target.value.split(/[、,，]/).map((x) => x.trim()).filter(Boolean) } })} />
        )}
      </div>
      {resource.fields.length > 0 && (
        <div className="access-grant-row">
          <span className="access-grant-label">字段</span>
          <label>全部字段
            <select value={grant.fields['*'] ?? ''} onChange={(e) => setField('*', e.target.value as FieldMode | '')}>
              <option value="">逐项设置（未设置的隐藏）</option>
              {Object.entries(catalog.field_modes).map(([mode, label]) => <option key={mode} value={mode}>{label}</option>)}
            </select>
          </label>
          <button type="button" className="quiet" onClick={() => setShowFields((v) => !v)}>
            {showFields ? '收起逐项设置' : `逐项设置（${resource.fields.length} 项）`}
          </button>
          {showFields && (
            <div className="access-fields">
              {resource.fields.map((field) => (
                <label key={field.key}>{field.label}
                  <select value={grant.fields[field.key] ?? ''} onChange={(e) => setField(field.key, e.target.value as FieldMode | '')}>
                    <option value="">{grant.fields['*'] ? '同全部字段' : '隐藏'}</option>
                    {Object.entries(catalog.field_modes).map(([mode, label]) => <option key={mode} value={mode}>{label}</option>)}
                  </select>
                </label>
              ))}
            </div>
          )}
        </div>
      )}
      <button type="button" className="quiet access-remove" onClick={onRemove}>移除此授权</button>
    </fieldset>
  );
}

export function AccessRoles() {
  const [catalog, setCatalog] = useState<AccessCatalog | null>(null);
  const [roles, setRoles] = useState<Role[]>([]);
  const [principals, setPrincipals] = useState<Principal[]>([]);
  const [employees, setEmployees] = useState<EmployeeRef[]>([]);
  const [error, setError] = useState('');
  const [selected, setSelected] = useState<Role | null>(null);
  const [draft, setDraft] = useState<RoleData>(EMPTY);
  const [reason, setReason] = useState('');
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState('');
  const [adding, setAdding] = useState('');

  const load = useCallback(async () => {
    setError('');
    try {
      const [c, r, p, e] = await Promise.all([getAccessCatalog(), listRoles(), listPrincipals(), listEmployees()]);
      setCatalog(c); setRoles(r.items); setPrincipals(p.items); setEmployees(e.items);
    } catch (err) {
      setError(message(err));
    }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const departments = useMemo(() => [...new Set(employees.map((e) => e.data.department).filter((d): d is string => !!d))].sort(), [employees]);
  const open = (role: Role | null) => { setSelected(role); setDraft(role ? structuredClone(role.data) : structuredClone(EMPTY)); setReason(''); setNotice(''); setError(''); };
  const toggleMember = (kind: 'actors' | 'employees', id: string) => setDraft((d) => ({ ...d, members: { ...d.members,
    [kind]: d.members[kind].includes(id) ? d.members[kind].filter((x) => x !== id) : [...d.members[kind], id] } }));

  const save = async () => {
    setSaving(true); setError(''); setNotice('');
    try {
      const saved = await saveRole(draft, selected?.version ?? 0, reason.trim());
      await load();
      open({ ...saved, changes: (selected?.changes ?? 0) + 1 });
      setNotice('角色已保存，成员下次操作时按新授权生效。');
    } catch (err) {
      setError(message(err));
    } finally {
      setSaving(false);
    }
  };

  if (!catalog) {
    return error ? <div className="react-error" role="alert"><p>{error}</p><button type="button" onClick={() => void load()}>重新读取</button></div>
      : <p>正在读取角色与授权…</p>;
  }
  const unused = catalog.resources.filter((r) => !draft.grants.some((g) => g.resource === r.key));

  return (
    <div className="access-layout">
      <section className="panel access-list" aria-label="角色列表">
        <div className="panel-heading"><h2>角色</h2><button type="button" className="primary" onClick={() => open(null)}>新建角色</button></div>
        {roles.length === 0 && <p className="muted">还没有自定义角色。现有的职能岗位授权继续有效。</p>}
        <ul>
          {roles.map((role) => (
            <li key={role.id}>
              <button type="button" aria-current={selected?.id === role.id} onClick={() => open(role)}>
                <strong>{role.data.name}</strong>
                <span className="muted">{role.data.code} · {role.data.members.actors.length + role.data.members.employees.length} 名成员 · {role.data.grants.length} 项授权</span>
                {!role.data.enabled && <span className="biz-state" data-state="cancelled">停用</span>}
              </button>
            </li>
          ))}
        </ul>
      </section>

      <section className="panel access-editor" aria-label="角色设置">
        <div className="panel-heading"><h2>{selected ? '编辑角色：' + selected.data.name : '新建角色'}</h2>
          {selected && <span className="muted">第 {selected.version} 版 · {selected.changes} 次修改</span>}</div>
        <div className="business-form-grid">
          <label>角色编码<input value={draft.code} disabled={!!selected} maxLength={64} placeholder="例如 hr-rd"
            onChange={(e) => setDraft({ ...draft, code: e.target.value })} /></label>
          <label>角色名称<input value={draft.name} maxLength={100} placeholder="例如 研发中心人事专员"
            onChange={(e) => setDraft({ ...draft, name: e.target.value })} /></label>
          <label className="check-row"><input type="checkbox" checked={draft.enabled} onChange={(e) => setDraft({ ...draft, enabled: e.target.checked })} />启用此角色</label>
        </div>

        <h3>成员</h3>
        <p className="muted">账号：已登录过工作台的统一账号。员工：已与账号关联的员工，换账号后授权随员工保留。</p>
        <div className="access-chips access-chips-scroll" aria-label="账号成员">
          {principals.map((p) => (
            <label key={p.actor} className="access-chip"><input type="checkbox" checked={draft.members.actors.includes(p.actor)}
              onChange={() => toggleMember('actors', p.actor)} />{p.display_name}</label>
          ))}
        </div>
        <div className="access-chips access-chips-scroll" aria-label="员工成员">
          {employees.map((e) => (
            <label key={e.id} className="access-chip"><input type="checkbox" checked={draft.members.employees.includes(e.id)}
              onChange={() => toggleMember('employees', e.id)} />{e.data.name} · {e.data.code}</label>
          ))}
        </div>

        <h3>授权项</h3>
        <p className="muted">每一项单独生效：动作和数据范围不会跨授权项组合。账号的平台角色仍是上限（只读账号不能修改，审核需审核角色）。</p>
        {draft.grants.map((grant, index) => (
          <GrantEditor key={grant.resource} grant={grant} catalog={catalog} departments={departments} employees={employees}
            onChange={(g) => setDraft({ ...draft, grants: draft.grants.map((x, i) => (i === index ? g : x)) })}
            onRemove={() => setDraft({ ...draft, grants: draft.grants.filter((_, i) => i !== index) })} />
        ))}
        {unused.length > 0 && (
          <div className="access-add">
            <select aria-label="添加授权的功能" value={adding} onChange={(e) => setAdding(e.target.value)}>
              <option value="">选择要授权的功能…</option>
              {unused.map((r) => <option key={r.key} value={r.key}>{r.label}</option>)}
            </select>
            <button type="button" disabled={!adding} onClick={() => {
              const resource = catalog.resources.find((r) => r.key === adding);
              if (resource) setDraft({ ...draft, grants: [...draft.grants, newGrant(resource)] });
              setAdding('');
            }}>添加授权</button>
          </div>
        )}
        {draft.grants.length > 0 && (
          <ul className="access-summary" aria-label="授权摘要">{draft.grants.map((g) => <li key={g.resource}>{describeGrant(g, catalog)}</li>)}</ul>
        )}

        <label>调整原因<textarea value={reason} minLength={2} maxLength={1000} placeholder="例如：新增研发中心人事专员"
          onChange={(e) => setReason(e.target.value)} /></label>
        {error && <div className="react-error" role="alert"><p>{error}</p></div>}
        {notice && <p className="access-notice" role="status">{notice}</p>}
        <div className="actions">
          <button type="button" className="primary" disabled={saving || reason.trim().length < 2 || !draft.code || !draft.name} onClick={() => void save()}>
            {saving ? '正在保存…' : '保存角色'}
          </button>
        </div>
      </section>
    </div>
  );
}
