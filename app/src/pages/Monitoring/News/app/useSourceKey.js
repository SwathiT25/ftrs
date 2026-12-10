import { createContext, useContext } from 'react'
import { useParams } from 'react-router-dom'

/** Set by a source workspace (GDELT, SATP) so the pages shown inside it know which source they are for. */
export const SourceKeyContext = createContext(null)

/** The source a page is for: the :sourceKey in its address, or the workspace it sits in. */
export function useSourceKey() {
  const { sourceKey } = useParams()
  const fromWorkspace = useContext(SourceKeyContext)
  return sourceKey || fromWorkspace
}
