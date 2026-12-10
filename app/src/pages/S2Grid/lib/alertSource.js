// Which data source an alert click belongs to. GDELT alerts carry numeric event ids; EVG alerts carry the EVG event id ("EV-...") and mark their items
// with data_source 'evg' (backend/s2grid_backend/evg_alerts.py), so a click can open the right view.
export const isEvgEventId = (id) => typeof id === 'string' && id.startsWith('EV-')
export const isEvgEntry = (entry) => Boolean(entry && ((entry.items || []).some(i => i?.data_source === 'evg') || (entry.eventIds || []).some(isEvgEventId)))
