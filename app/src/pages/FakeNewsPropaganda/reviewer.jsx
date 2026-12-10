// The reviewer is whoever is signed in to the platform: their username is saved with each label, so nobody is asked for a name.
import { useAuth as usePlatformAuth } from '../../auth/AuthContext'

export function useReviewer() {
  const { user } = usePlatformAuth()
  return { name: user?.username ? String(user.username).toLowerCase() : '', save: () => {}, clear: null, signedIn: true }
}

// The review pages show this when there is no name. Inside the platform that cannot happen (every route needs a session), so it renders nothing.
export function NameForm() {
  return null
}
