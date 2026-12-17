import type { Mailbox } from '../api/client'

/** A label's full name, from the top: ["Shopping", "Amazon"]. */
export function labelParts(box: Mailbox, all: Mailbox[]): string[] {
  const byId = new Map(all.map((b) => [b.id, b]))
  const parts: string[] = []
  let cur: Mailbox | undefined = box
  for (let i = 0; cur && i < 10; i++) {
    parts.unshift(cur.name)
    cur = cur.parent_id ? byId.get(cur.parent_id) : undefined
  }
  return parts
}

/** "Shopping › Amazon": how a label is named where there's no tree to show it in. */
export function labelPath(box: Mailbox, all: Mailbox[]): string {
  return labelParts(box, all).join(' › ')
}

export interface LabelRow {
  box: Mailbox
  depth: number
  hasChildren: boolean
}

/** Labels as a tree, in display order: each one followed by the labels inside it.
 * Siblings keep the order they came in; a label whose parent isn't a label is a root. */
export function labelTree(labels: Mailbox[]): LabelRow[] {
  const ids = new Set(labels.map((b) => b.id))
  const children = new Map<string | null, Mailbox[]>()
  for (const b of labels) {
    const parent = b.parent_id && ids.has(b.parent_id) ? b.parent_id : null
    const list = children.get(parent) ?? []
    list.push(b)
    children.set(parent, list)
  }
  const out: LabelRow[] = []
  const seen = new Set<string>()
  const walk = (parent: string | null, depth: number) => {
    for (const b of children.get(parent) ?? []) {
      if (seen.has(b.id)) continue // a loop in bad data: show each label once
      seen.add(b.id)
      const kids = children.get(b.id) ?? []
      out.push({ box: b, depth, hasChildren: kids.length > 0 })
      walk(b.id, depth + 1)
    }
  }
  walk(null, 0)
  return out
}

/** Labels sorted by full name, each with that name, for pickers. */
export function labelOptions(labels: Mailbox[], all: Mailbox[]): { box: Mailbox; path: string }[] {
  return labels
    .map((box) => ({ box, path: labelPath(box, all) }))
    .sort((a, b) => a.path.localeCompare(b.path, undefined, { sensitivity: 'base' }))
}
