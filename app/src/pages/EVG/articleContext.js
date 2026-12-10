import { createContext, useContext } from 'react'

/** `useOpenArticle()(article_id, { eventId })` opens the article popup (ArticleModal's provider shows it once, above the page). `eventId` (optional) is the event the viewer came
 *  from: the popup can highlight the part of the article that belongs to it. */
export const ArticleContext = createContext(() => {})
export const useOpenArticle = () => useContext(ArticleContext)
