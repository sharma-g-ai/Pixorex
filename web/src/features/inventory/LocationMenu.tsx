import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react'
import { createPortal } from 'react-dom'
import type { PublishedPlace } from '../../api/locations'
import { Icon } from '../../components/icons'
import { pathTo } from './inventoryFilters'

interface LocationMenuProps {
  places: PublishedPlace[]
  /** The picked place's node id; '' = all locations. */
  value: string
  onChange: (nodeId: string) => void
}

/** One open list: the unit's top places, or the places inside one of them. */
interface Level {
  parent: PublishedPlace | null
  nodes: PublishedPlace[]
  left: number
  top: number
}

const WIDTH = 248
const GAP = 4

/**
 * The Location column's funnel, opening a cascading menu like a desktop right-click menu: a place
 * with places inside shows ›, and pointing at it (or →) opens them beside it. "All of <place>"
 * counts the place and everything inside it. The lists sit on the screen, not inside the table,
 * so a deep tree is never cut off; a list that would leave the window opens to the left instead.
 */
export function LocationMenu({ places, value, onChange }: LocationMenuProps) {
  const [levels, setLevels] = useState<Level[] | null>(null)
  const [focusLevel, setFocusLevel] = useState<number | null>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const panels = useRef<(HTMLDivElement | null)[]>([])

  const picked = pathTo(places, value)

  const close = (refocus: boolean) => {
    setLevels(null)
    setFocusLevel(null)
    if (refocus) trigger.current?.focus()
  }

  const open = (withKeyboard: boolean) => {
    const rect = trigger.current?.getBoundingClientRect()
    if (!rect) return
    const left = Math.max(8, Math.min(rect.left, window.innerWidth - WIDTH - 8))
    setLevels([{ parent: null, nodes: places, left, top: rect.bottom + 6 }])
    setFocusLevel(withKeyboard ? 0 : null)
  }

  /** Opens the places inside `node`, beside its row in list `at`. */
  const openInside = (
    at: number,
    node: PublishedPlace,
    row: HTMLElement,
    withKeyboard: boolean,
  ) => {
    const rect = row.getBoundingClientRect()
    const fitsRight = rect.right + GAP + WIDTH <= window.innerWidth - 8
    const left = fitsRight ? rect.right + GAP : Math.max(8, rect.left - GAP - WIDTH)
    setLevels((now) =>
      now
        ? [...now.slice(0, at + 1), { parent: node, nodes: node.children, left, top: rect.top - 6 }]
        : now,
    )
    setFocusLevel(withKeyboard ? at + 1 : null)
  }

  const pick = (nodeId: string) => {
    onChange(nodeId)
    close(true)
  }

  // Click outside, scrolling or resizing closes the menu.
  useEffect(() => {
    if (!levels) return
    const outside = (e: MouseEvent) => {
      const target = e.target as Node
      if (trigger.current?.contains(target)) return
      if (panels.current.some((p) => p?.contains(target))) return
      close(false)
    }
    const away = () => close(false)
    document.addEventListener('mousedown', outside)
    window.addEventListener('resize', away)
    window.addEventListener('scroll', away, true)
    return () => {
      document.removeEventListener('mousedown', outside)
      window.removeEventListener('resize', away)
      window.removeEventListener('scroll', away, true)
    }
  }, [levels])

  // A list opened from the keyboard takes the focus on its first row.
  useEffect(() => {
    if (focusLevel === null) return
    panels.current[focusLevel]?.querySelector<HTMLButtonElement>('[role="menuitem"]')?.focus()
  }, [focusLevel, levels])

  const onKey = (at: number) => (e: KeyboardEvent<HTMLDivElement>) => {
    const rows = Array.from(
      panels.current[at]?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]') ?? [],
    )
    const here = rows.indexOf(document.activeElement as HTMLButtonElement)
    const go = (i: number) => rows[(i + rows.length) % rows.length]?.focus()
    if (e.key === 'ArrowDown') go(here + 1)
    else if (e.key === 'ArrowUp') go(here - 1)
    else if (e.key === 'Home') go(0)
    else if (e.key === 'End') go(rows.length - 1)
    else if (e.key === 'ArrowRight' && rows[here]?.getAttribute('aria-haspopup')) rows[here].click()
    else if (e.key === 'ArrowLeft' && at > 0) {
      setLevels((now) => (now ? now.slice(0, at) : now))
      setFocusLevel(null)
      panels.current[at - 1]?.querySelector<HTMLButtonElement>('[aria-expanded="true"]')?.focus()
    } else if (e.key === 'Escape' || e.key === 'Tab') close(e.key === 'Escape')
    else return
    e.preventDefault()
  }

  const pickedIds = new Set(picked.map((p) => p.node_id))

  return (
    <>
      <button
        ref={trigger}
        type="button"
        aria-label="Filter by Location"
        aria-haspopup="menu"
        aria-expanded={levels !== null}
        data-active={value ? 'true' : undefined}
        title={picked.length ? picked.map((p) => p.name).join(' › ') : 'All locations'}
        className={`grid size-6 place-items-center rounded-md hover:bg-page ${
          value ? 'bg-brand-navy-soft text-brand-navy' : 'text-ink-subtle'
        }`}
        onClick={() => (levels ? close(false) : open(false))}
        onKeyDown={(e) => {
          if (e.key === 'ArrowDown' || e.key === 'ArrowRight') {
            e.preventDefault()
            open(true)
          }
        }}
      >
        <Icon name="filter" size={13} />
      </button>
      {levels &&
        createPortal(
          levels.map((level, at) => (
            <Panel
              key={`${at}-${level.parent?.node_id ?? 'top'}`}
              level={level}
              ref={(el) => {
                panels.current[at] = el
              }}
              onKeyDown={onKey(at)}
              label={level.parent ? `Places in ${level.parent.name}` : 'Locations'}
            >
              <Row
                label={level.parent ? `All of ${level.parent.name}` : 'All locations'}
                hint={level.parent ? 'This place and everything inside it' : undefined}
                chosen={value === (level.parent?.node_id ?? '')}
                onPoint={() => setLevels((now) => (now ? now.slice(0, at + 1) : now))}
                onPick={() => pick(level.parent?.node_id ?? '')}
              />
              {level.nodes.length > 0 && <hr className="my-1 border-line-soft" />}
              {level.nodes.map((node) => {
                const inside = node.children.length > 0
                const isOpen = levels[at + 1]?.parent?.node_id === node.node_id
                return (
                  <Row
                    key={node.node_id}
                    label={node.name}
                    chosen={value === node.node_id}
                    onPath={!inside ? false : pickedIds.has(node.node_id) && value !== node.node_id}
                    opens={inside}
                    isOpen={isOpen}
                    onPoint={(row) =>
                      inside
                        ? !isOpen && openInside(at, node, row, false)
                        : setLevels((now) => (now ? now.slice(0, at + 1) : now))
                    }
                    onPick={(row, keyboard) =>
                      inside ? openInside(at, node, row, keyboard) : pick(node.node_id)
                    }
                  />
                )
              })}
            </Panel>
          )),
          document.body,
        )}
    </>
  )
}

interface PanelProps {
  level: Level
  label: string
  ref: (el: HTMLDivElement | null) => void
  onKeyDown: (e: KeyboardEvent<HTMLDivElement>) => void
  children: React.ReactNode
}

/** One list, kept inside the window: moved up when it would run off the bottom. */
function Panel({ level, label, ref, onKeyDown, children }: PanelProps) {
  const box = useRef<HTMLDivElement | null>(null)
  const [top, setTop] = useState(level.top)
  useLayoutEffect(() => {
    const height = box.current?.offsetHeight ?? 0
    setTop(Math.max(8, Math.min(level.top, window.innerHeight - height - 8)))
  }, [level.top])
  return (
    <div
      ref={(el) => {
        box.current = el
        ref(el)
      }}
      role="menu"
      aria-label={label}
      tabIndex={-1}
      onKeyDown={onKeyDown}
      style={{ left: level.left, top, width: WIDTH }}
      className="fixed z-50 max-h-[70vh] overflow-y-auto rounded-xl border border-line bg-surface p-1 shadow-lg"
    >
      {children}
    </div>
  )
}

interface RowProps {
  label: string
  hint?: string
  chosen: boolean
  /** The picked place is somewhere inside this one. */
  onPath?: boolean
  opens?: boolean
  isOpen?: boolean
  onPoint: (row: HTMLElement) => void
  onPick: (row: HTMLElement, keyboard: boolean) => void
}

function Row({ label, hint, chosen, onPath, opens, isOpen, onPoint, onPick }: RowProps) {
  return (
    <button
      type="button"
      role="menuitem"
      aria-haspopup={opens ? 'menu' : undefined}
      aria-expanded={opens ? Boolean(isOpen) : undefined}
      aria-current={chosen ? 'true' : undefined}
      className={`flex w-full items-center gap-2 rounded-md px-2.5 py-2 text-left text-body outline-none hover:bg-brand-navy-soft focus-visible:bg-brand-navy-soft ${
        isOpen ? 'bg-brand-navy-soft' : ''
      } ${chosen ? 'font-semibold text-brand-navy' : 'text-ink'}`}
      onMouseEnter={(e) => onPoint(e.currentTarget)}
      onClick={(e) => onPick(e.currentTarget, e.detail === 0)}
    >
      <span className="flex w-4 shrink-0 justify-center">
        {chosen ? (
          <Icon name="check" size={14} />
        ) : onPath ? (
          <span aria-hidden className="size-1.5 rounded-full bg-brand-accent" />
        ) : null}
      </span>
      <span className="min-w-0 grow">
        <span className="block truncate">{label}</span>
        {hint && <span className="block text-meta font-normal text-ink-subtle">{hint}</span>}
      </span>
      {opens && (
        <span aria-hidden className="shrink-0 text-ink-subtle">
          ›
        </span>
      )}
    </button>
  )
}
