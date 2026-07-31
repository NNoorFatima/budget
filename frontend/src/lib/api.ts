/**
 * The single place a network request is made. Everything else calls through
 * here, so retries, auth or a base URL only ever have to be added once - and
 * a component never has to remember that `fetch` does not throw on a 500.
 */

export class ApiError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

export async function getJson<T>(path: string): Promise<T> {
  const response = await fetch(path, { headers: { Accept: 'application/json' } })
  // fetch only rejects on a network failure - a 404 or a 500 resolves happily
  // with ok === false. Forgetting this check is the classic silent bug.
  if (!response.ok) {
    throw new ApiError(response.status, `${response.status} ${response.statusText}`)
  }
  return (await response.json()) as T
}
