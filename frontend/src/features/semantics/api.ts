/**
 * Single-source platform engineering semantics loader (`GET /api/deployment/semantics`).
 * Fetches once per session and shares the immutable contract across all workbench pages.
 */

import { useEffect, useState } from 'react'

import { errorMessage } from '../../i18n'
import { request } from '../../shared/http'
import type { EngineeringSemantics, PlatformSemanticsDoc } from '../../types'

type DomainMap = Record<string, Record<string, EngineeringSemantics>>

export interface PlatformSemanticsState {
  domains: DomainMap
  error: string | null
}

let cachedDomains: DomainMap | null = null
let inflight: Promise<DomainMap> | null = null

export function loadPlatformSemantics(): Promise<DomainMap> {
  if (cachedDomains) return Promise.resolve(cachedDomains)
  if (!inflight) {
    inflight = request<{ semantics?: PlatformSemanticsDoc }>('/deployment/semantics')
      .then((res) => {
        const domains = res?.semantics?.domains
        if (!domains || typeof domains !== 'object' || Array.isArray(domains)) {
          throw new Error('Platform semantics contract missing domains')
        }
        cachedDomains = domains
        return cachedDomains
      })
      .catch((err) => {
        inflight = null
        throw err
      })
  }
  return inflight
}

export function usePlatformSemantics(): PlatformSemanticsState {
  const [domains, setDomains] = useState<DomainMap>(() => cachedDomains ?? {})
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (cachedDomains) {
      setDomains(cachedDomains)
      setError(null)
      return
    }
    let active = true
    loadPlatformSemantics()
      .then((loaded) => {
        if (!active) return
        setDomains(loaded)
        setError(null)
      })
      .catch((err: unknown) => {
        if (!active) return
        setError(errorMessage(err))
      })
    return () => {
      active = false
    }
  }, [])

  return { domains, error }
}

export function domainSemantics(
  domains: DomainMap,
  domain: string,
  field: string,
): EngineeringSemantics | undefined {
  return domains[domain]?.[field]
}
