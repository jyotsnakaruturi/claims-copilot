import { createContext, useContext, useState } from 'react'
import { api, session } from './api'

const AuthContext = createContext(null)

export function AuthProvider({ children }) {
  const [user, setUser] = useState(session.user)

  async function login(email, password) {
    const data = await api('/auth/login', { method: 'POST', json: { email, password } })
    session.save(data.token, data.user)
    setUser(data.user)
    return data.user
  }

  async function changePassword(current, next) {
    const data = await api('/auth/password', { method: 'POST', json: { current_password: current, new_password: next } })
    session.save(data.token, data.user)
    setUser(data.user)
    return data.user
  }

  function logout() {
    session.clear()
    setUser(null)
  }

  return <AuthContext.Provider value={{ user, login, changePassword, logout }}>{children}</AuthContext.Provider>
}

export const useAuth = () => useContext(AuthContext)
