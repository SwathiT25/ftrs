import { create } from 'zustand'

// Separate from ../../store/appStore.js on purpose (app.md AD-7) so the
// legacy app and this new section cannot interfere with each other's
// state. Holds only client-side UI state (filters, dialogs, toasts) --
// server data always comes from useApiResource, never cached here.
const useTrustedSourcesStore = create((set) => ({
  // Pipelines page filters
  pipelineFilters: { status: '', pipeline_name: '', page: 1, limit: 20 },
  setPipelineFilters: (patch) => set((s) => ({ pipelineFilters: { ...s.pipelineFilters, ...patch } })),

  // Statistics page filters
  statsFilters: { date_range: '7d', group_by: 'day' },
  setStatsFilters: (patch) => set((s) => ({ statsFilters: { ...s.statsFilters, ...patch } })),

  // Generic dialog state (add/edit/delete) shared by Sources/Keywords pages
  dialog: null, // { kind: 'add'|'edit'|'delete', entity: 'source'|'keyword', data }
  openDialog: (kind, entity, data = null) => set({ dialog: { kind, entity, data } }),
  closeDialog: () => set({ dialog: null }),

  // Toast/snackbar
  toast: null, // { message, tone: 'success'|'error'|'info' }
  showToast: (message, tone = 'info') => set({ toast: { message, tone, id: Date.now() } }),
  clearToast: () => set({ toast: null }),
}))

export default useTrustedSourcesStore
