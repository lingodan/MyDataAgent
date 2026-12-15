import { useCallback, useEffect, useRef, useState } from 'react'
import { errorText } from './format'

export const SETTINGS_LEFT_EVENT = 'k1data:settings-left'

interface ProviderItem {
  id: string
  available: boolean
}

interface ProviderConfig {
  enabled: boolean
  defaultProvider: string | null
  providers: ProviderItem[]
}

export function useProviderConfig<T extends ProviderConfig>(
  load: () => Promise<T>,
) {
  const [config, setConfig] = useState<T | null>(null)
  const [configError, setConfigError] = useState<string | null>(null)
  const [provider, setProvider] = useState('')
  // Bumped on every successful refetch so views can drop stale previews.
  const [revision, setRevision] = useState(0)
  const loadRef = useRef(load)
  const requestRef = useRef(0)
  loadRef.current = load

  const refresh = useCallback(async () => {
    const requestId = ++requestRef.current
    setConfigError(null)
    try {
      const next = await loadRef.current()
      if (requestId !== requestRef.current) return
      setConfig(next)
      const available = next.providers.filter((item) => item.available)
      const preferred =
        available.find((item) => item.id === next.defaultProvider) ?? available[0]
      setProvider(preferred?.id ?? '')
      setRevision((value) => value + 1)
    } catch (error) {
      if (requestId !== requestRef.current) return
      setConfig(null)
      setProvider('')
      setRevision((value) => value + 1)
      setConfigError(errorText(error))
    }
  }, [])

  useEffect(() => {
    void refresh()
  }, [refresh])

  useEffect(() => {
    const handleSettingsLeft = () => {
      void refresh()
    }
    window.addEventListener(SETTINGS_LEFT_EVENT, handleSettingsLeft)
    return () => {
      window.removeEventListener(SETTINGS_LEFT_EVENT, handleSettingsLeft)
    }
  }, [refresh])

  return { config, configError, provider, setProvider, revision, refresh }
}
