/**
 * Single-source platform engineering semantics loader (`GET /api/deployment/semantics`).
 * Fetches once per session and shares the immutable contract across all workbench pages.
 */

import { useEffect, useState } from 'react'

import { request } from '../../shared/http'
import type { EngineeringSemantics, PlatformSemanticsDoc } from '../../types'

type DomainMap = Record<string, Record<string, EngineeringSemantics>>

let cachedDomains: DomainMap | null = null
let inflight: Promise<DomainMap> | null = null

export function loadPlatformSemantics(): Promise<DomainMap> {
  if (cachedDomains) return Promise.resolve(cachedDomains)
  if (!inflight) {
    inflight = request<{ semantics: PlatformSemanticsDoc }>('/deployment/semantics')
      .then((res) => {
        cachedDomains = res.semantics?.domains ?? {}
        return cachedDomains
      })
      .catch(() => {
        inflight = null
        return {}
      })
  }
  return inflight
}

export function usePlatformSemantics(): DomainMap {
  const [domains, setDomains] = useState<DomainMap>(() => cachedDomains ?? {})

  useEffect(() => {
    if (cachedDomains) {
      setDomains(cachedDomains)
      return
    }
    let active = true
    void loadPlatformSemantics().then((loaded) => {
      if (active && Object.keys(loaded).length > 0) setDomains(loaded)
    })
    return () => {
      active = false
    }
  }, [])

  return domains
}

export function domainSemantics(
  domains: DomainMap,
  domain: string,
  field: string,
): EngineeringSemantics | undefined {
  return domains[domain]?.[field]
}
