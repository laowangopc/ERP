import { useCallback, useEffect, useState } from 'react';
import { ApiError, getDictionary, saveDictionary, type DictionaryCategory } from '../lib/api';

const message = (error: unknown) => (error instanceof ApiError ? error.message : '字典暂不可读取，请刷新重试。');

export function Dictionary() {
  const [categories, setCategories] = useState<DictionaryCategory[]>([]);
  const [canManage, setCanManage] = useState(false);
  const [active, setActive] = useState('');
  const [items, setItems] = useState<DictionaryCategory['items']>([]);
  const [newValue, setNewValue] = useState('');
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  const load = useCallback(async (keep?: string) => {
    setLoading(true); setError('');
    try {
      const result = await getDictionary();
      setCategories(result.categories); setCanManage(result.can_manage);
      const current = result.categories.find((c) => c.category === keep) ?? result.categories[0];
      setActive(current?.category ?? ''); setItems(current ? structuredClone(current.items) : []);
    } catch (err) {
      setError(message(err));
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const category = categories.find((c) => c.category === active);
  const select = (key: string) => {
    const next = categories.find((c) => c.category === key);
    setActive(key); setItems(next ? structuredClone(next.items) : []); setNotice(''); setError(''); setReason('');
  };
  const move = (index: number, delta: number) => setItems((list) => {
    const target = index + delta;
    if (target < 0 || target >= list.length) return list;
    const copy = [...list];
    [copy[index], copy[target]] = [copy[target], copy[index]];
    return copy;
  });
  const add = () => {
    const value = newValue.trim();
    if (!value) return;
    if (items.some((x) => x.value === value)) { setError('“' + value + '”已在列表中。'); return; }
    setItems([...items, { value, enabled: true }]); setNewValue(''); setError('');
  };
  const dirty = category && JSON.stringify(category.items) !== JSON.stringify(items);
  const save = async () => {
    if (!category) return;
    setSaving(true); setError(''); setNotice('');
    try {
      await saveDictionary(category.category, items, category.version, reason.trim());
      setNotice('已保存，各表单的下拉选项随即更新。');
      setReason('');
      await load(category.category);
    } catch (err) {
      setError(message(err));
    } finally {
      setSaving(false);
    }
  };

  if (loading && !categories.length) return <p>正在读取字典…</p>;
  return (
    <div className="access-layout">
      <section className="panel access-list" aria-label="字典类别">
        <div className="panel-heading"><h2>字典类别</h2></div>
        <ul>
          {categories.map((c) => (
            <li key={c.category}>
              <button type="button" aria-current={c.category === active} onClick={() => select(c.category)}>
                <strong>{c.label}</strong>
                <span className="muted">{c.items.filter((x) => x.enabled).length} 项启用{c.version === 0 ? ' · 默认' : ''}</span>
              </button>
            </li>
          ))}
        </ul>
      </section>
      <section className="panel access-editor" aria-label="字典选项">
        <div className="panel-heading"><h2>{category?.label ?? '字典'}</h2>
          {!canManage && <span className="muted">只读：需要“字典与业务规则”的修改权限</span>}</div>
        {items.length === 0 && <p className="muted">暂无选项。</p>}
        <ol className="dictionary-items">
          {items.map((item, index) => (
            <li key={item.value} data-disabled={!item.enabled || undefined}>
              <span>{item.value}</span>
              {!item.enabled && <span className="biz-state" data-state="cancelled">停用</span>}
              {canManage && (
                <span className="dictionary-item-actions">
                  <button type="button" className="quiet" aria-label={'上移 ' + item.value} disabled={index === 0} onClick={() => move(index, -1)}>上移</button>
                  <button type="button" className="quiet" aria-label={'下移 ' + item.value} disabled={index === items.length - 1} onClick={() => move(index, 1)}>下移</button>
                  <button type="button" className="quiet" onClick={() => setItems(items.map((x, i) => (i === index ? { ...x, enabled: !x.enabled } : x)))}>
                    {item.enabled ? '停用' : '启用'}
                  </button>
                </span>
              )}
            </li>
          ))}
        </ol>
        {canManage && (
          <>
            <div className="access-add">
              <input aria-label="新选项" placeholder="新选项" maxLength={100} value={newValue}
                onChange={(e) => setNewValue(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); add(); } }} />
              <button type="button" onClick={add} disabled={!newValue.trim()}>添加</button>
            </div>
            <p className="muted">已被单据使用的选项请“停用”而不是删除，历史单据保持原值。</p>
            <label>调整原因<textarea value={reason} maxLength={1000} placeholder="例如：新增学历选项" onChange={(e) => setReason(e.target.value)} /></label>
            {error && <div className="react-error" role="alert"><p>{error}</p></div>}
            {notice && <p className="access-notice" role="status">{notice}</p>}
            <div className="actions">
              <button type="button" className="primary" disabled={saving || !dirty || reason.trim().length < 2} onClick={() => void save()}>
                {saving ? '正在保存…' : '保存字典'}
              </button>
            </div>
          </>
        )}
        {!canManage && error && <div className="react-error" role="alert"><p>{error}</p></div>}
      </section>
    </div>
  );
}
