// The class an event row is shown under. v4.1 rows carry class_*; legacy rows
// fall back to the CAMEO code/description. eventcode in v4.1 is RAW CAMEO and
// must not be used as the label there.
export function eventClass(ev) {
  if (!ev) return { code: '', name: '', path: '' }
  if (ev.class_code) {
    return { code: ev.class_code, name: ev.class_name || ev.description || '', path: ev.class_path || ev.class_name || '' }
  }
  return { code: ev.eventcode ?? '', name: ev.description || '', path: ev.description || '' }
}

const PATH_SPLIT = /\s+[>\u203a]\s+/

/** The label an event row shows in the v4.1 event list: its domain by default, or the topic / category when
 * that node is what the taxonomy filter has ticked (`selected` is the minimal ticked code set, so a ticked
 * domain stands for all of it and a ticked topic or category is shown at its own level). */
export function eventClassForSelection(ev, selected = []) {
  const base = eventClass(ev)
  const code = ev?.class_code
  if (!code) return base
  const hit = (selected || [])
    .filter(s => code === s || code.startsWith(`${s}.`))
    .sort((a, b) => b.length - a.length)[0]
  const nodeCode = hit || code.split('.')[0]
  const depth = nodeCode.split('.').length
  const parts = (base.path || '').split(PATH_SPLIT)
  const name = parts.length >= depth ? parts[depth - 1] : (depth === 3 ? base.name : parts[0] || base.name)
  return { code: nodeCode, name, path: base.path }
}
