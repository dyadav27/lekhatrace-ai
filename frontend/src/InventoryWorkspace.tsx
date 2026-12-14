import { useCallback, useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import './InventoryWorkspace.css'

type Api = (path: string, init?: RequestInit) => Promise<Response>
type Row = Record<string, unknown>

export function InventoryWorkspace({ api }: { api: Api }) {
  const [items, setItems] = useState<Row[]>([])
  const [units, setUnits] = useState<Row[]>([])
  const [warehouses, setWarehouses] = useState<Row[]>([])
  const [accounts, setAccounts] = useState<Row[]>([])
  const [summary, setSummary] = useState<Row[]>([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const refresh = useCallback(async () => {
    try {
      const responses = await Promise.all(['/inventory/items', '/inventory/units', '/inventory/warehouses', '/inventory/summary', '/accounts'].map((path) => api(path)))
      const values = await Promise.all(responses.map((response) => response.json()))
      const failed = responses.findIndex((response) => !response.ok)
      if (failed >= 0) throw new Error(String(values[failed]?.message || 'Inventory data could not be loaded.'))
      setItems(values[0]); setUnits(values[1]); setWarehouses(values[2]); setSummary(values[3]); setAccounts(values[4].items || values[4])
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Inventory data could not be loaded.') }
  }, [api])
  useEffect(() => { void refresh() }, [refresh])
  async function createItem(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); const formElement = event.currentTarget; setBusy(true); setError('')
    const form = new FormData(event.currentTarget)
    const data = Object.fromEntries(form.entries())
    data.stock_tracking_enabled = String(form.get('stock_tracking_enabled') === 'on')
    data.reorder_level = String(data.reorder_level || '0')
    try {
      const response = await api('/inventory/items', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) })
      const body = await response.json()
      if (!response.ok) throw new Error(body.message || 'Item could not be created.')
      formElement.reset(); await refresh()
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Item could not be created.') }
    finally { setBusy(false) }
  }
  async function createWarehouse(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); const formElement = event.currentTarget; setBusy(true); setError('')
    const form = new FormData(formElement)
    try {
      const response = await api('/inventory/warehouses', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(Object.fromEntries(form.entries())) })
      const body = await response.json()
      if (!response.ok) throw new Error(body.message || 'Warehouse could not be created.')
      formElement.reset(); await refresh()
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Warehouse could not be created.') }
    finally { setBusy(false) }
  }
  return <section className="page-content inventory-workspace"><div className="page-heading"><div><p className="eyebrow">STOCK CONTROL</p><h1>Inventory</h1><p className="page-subtitle">Company-scoped items, warehouses and weighted-average stock balances.</p></div><button className="button button-secondary" onClick={() => void refresh()}>Refresh</button></div>
    {error && <div className="inventory-error" role="alert">{error}</div>}
    <div className="inventory-stats"><article><span>Items</span><strong>{items.length}</strong></article><article><span>Warehouses</span><strong>{warehouses.length}</strong></article><article><span>Tracked balances</span><strong>{summary.length}</strong></article><article><span>Below reorder</span><strong>{summary.filter((r) => r.below_reorder_level).length}</strong></article></div>
    <div className="inventory-columns"><section className="documents-panel inventory-panel"><div className="section-heading"><div><h2>Item master</h2><p>Goods, services and explicit stock tracking.</p></div></div><form className="inventory-form" onSubmit={createItem}><input name="sku" placeholder="SKU / item code" required /><input name="name" placeholder="Item name" required /><select name="unit_id" required defaultValue=""><option value="" disabled>Unit of measure</option>{units.filter((u) => u.is_active).map((u) => <option key={String(u.id)} value={String(u.id)}>{String(u.code)} · {String(u.display_name)}</option>)}</select><select name="item_type" defaultValue="GOODS"><option>GOODS</option><option>SERVICE</option></select><select name="inventory_asset_account_id" defaultValue=""><option value="">Inventory asset account (required for tracked stock)</option>{accounts.filter((a) => a.account_type === 'ASSET' && a.is_active).map((a) => <option key={String(a.id)} value={String(a.id)}>{String(a.code)} · {String(a.name)}</option>)}</select><input name="reorder_level" type="number" min="0" step="0.0001" placeholder="Reorder level" /><label><input type="checkbox" name="stock_tracking_enabled" /> Track stock</label><button className="button button-primary" disabled={busy || !units.length}>{busy ? 'Saving…' : 'Add item'}</button></form>{!units.length && <p className="inventory-hint">No units of measure are available.</p>}<div className="inventory-list">{items.map((item) => <article key={String(item.id)}><div><strong>{String(item.name)}</strong><small>{String(item.sku)} · {String(item.item_type)}{item.stock_tracking_enabled ? ' · tracked' : ''}</small></div><span>{String(item.reorder_level)}</span></article>)}{!items.length && <p className="inventory-hint">No inventory items yet.</p>}</div></section>
      <section className="documents-panel inventory-panel"><div className="section-heading"><div><h2>Warehouses & stock</h2><p>On-hand units valued by weighted average cost.</p></div></div><form className="inventory-form" onSubmit={createWarehouse}><input name="code" placeholder="Warehouse code" required /><input name="name" placeholder="Warehouse name" required /><button className="button button-secondary" disabled={busy}>{busy ? 'Saving…' : 'Add warehouse'}</button></form><div className="inventory-hint">{warehouses.length ? `${warehouses.length} active warehouse${warehouses.length === 1 ? '' : 's'}` : 'Create a warehouse before recording stock.'}</div><div className="inventory-list">{summary.map((row) => <article key={`${row.item_id}:${row.warehouse_id}`}><div><strong>{String(row.item_name)} · {String(row.warehouse)}</strong><small>{String(row.sku)} · average cost ₹{String(row.average_cost)}</small></div><span>{String(row.quantity)} units<br />₹{(Number(row.value_paise) / 100).toFixed(2)}</span></article>)}{!summary.length && <p className="inventory-hint">No stock movements have been recorded.</p>}</div></section></div>
  </section>
}
