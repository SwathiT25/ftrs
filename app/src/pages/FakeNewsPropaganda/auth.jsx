// The pages of this module were written against their own small sign-in layer. Inside the platform the person is already signed in,
// so this keeps the same hook (`useAuth`) but answers it from the platform's session. Nothing here signs anyone in or out.
import { useAuth as usePlatformAuth } from '../../auth/AuthContext'

export function useAuth() {
  const { user } = usePlatformAuth()
  const isAdmin = user?.role === 'admin'

  return {
    mode: 'fortress',
    ready: true,
    error: null,
    user: user ? { username: user.username, fullName: user.full_name || '', role: isAdmin ? 'admin' : 'user' } : null,
  }
}
