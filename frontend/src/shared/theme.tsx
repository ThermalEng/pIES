/** Browser-local appearance preference, independent of users and projects. */
import { createContext, useContext, useState } from 'react'
import type { ReactNode } from 'react'
import { readBrowserPreference, writeBrowserPreference } from './browserPreferences'

type Theme = 'light' | 'dark'
const STORAGE_KEY = 'iesplan.theme'

function applyTheme(theme: Theme): void {
  document.documentElement.dataset.theme = theme
  const meta = document.querySelector<HTMLMetaElement>('meta[name="color-scheme"]')
  if (meta) meta.content = `only ${theme}`
}

/** Apply before React mounts so the first application render has the saved theme. */
export function initializeTheme(): Theme {
  const theme: Theme = readBrowserPreference(STORAGE_KEY) === 'dark' ? 'dark' : 'light'
  applyTheme(theme)
  return theme
}

const ThemeContext = createContext<{ theme: Theme; toggleTheme: () => void } | null>(null)

export function ThemeProvider({ initialTheme, children }: { initialTheme: Theme; children: ReactNode }) {
  const [theme, setTheme] = useState(initialTheme)
  const toggleTheme = () => {
    const next = theme === 'light' ? 'dark' : 'light'
    applyTheme(next)
    setTheme(next)
    writeBrowserPreference(STORAGE_KEY, next)
  }
  return <ThemeContext.Provider value={{ theme, toggleTheme }}>{children}</ThemeContext.Provider>
}

export function useTheme() {
  const context = useContext(ThemeContext)
  if (!context) throw new Error('useTheme requires ThemeProvider')
  return context
}
