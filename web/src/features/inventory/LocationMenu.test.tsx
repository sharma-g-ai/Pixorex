import { fireEvent, render, screen, within } from '@testing-library/react'
import { useState } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { PublishedPlace } from '../../api/locations'
import { LocationMenu } from './LocationMenu'

const leaf = (node_id: string, name: string): PublishedPlace => ({ node_id, name, children: [] })
const TREE: PublishedPlace[] = [
  {
    node_id: 'site',
    name: 'Site',
    children: [
      {
        node_id: 'store',
        name: 'Store',
        children: [leaf('rack1', 'Rack 1'), leaf('rack2', 'Rack 2')],
      },
      leaf('yard', 'Yard'),
    ],
  },
  leaf('gate', 'Gate'),
]

const changed = vi.fn()
function Menu({ start = '', places = TREE }: { start?: string; places?: PublishedPlace[] }) {
  const [value, setValue] = useState(start)
  return (
    <>
      <LocationMenu
        places={places}
        value={value}
        onChange={(v) => {
          changed(v)
          setValue(v)
        }}
      />
      <button type="button">Somewhere else</button>
    </>
  )
}

const funnel = () => screen.getByRole('button', { name: 'Filter by Location' })
const menu = (name: string) => screen.getByRole('menu', { name })
const noMenu = (name: string) => screen.queryByRole('menu', { name })
const item = (list: string, name: string | RegExp) =>
  within(menu(list)).getByRole('menuitem', { name })
const openMenu = () => fireEvent.click(funnel())

afterEach(() => {
  changed.mockReset()
  vi.restoreAllMocks()
})

describe('LocationMenu', () => {
  it('GIVEN nothing picked THEN the funnel is quiet and the top list starts with All locations', () => {
    render(<Menu />)
    expect(funnel()).not.toHaveAttribute('data-active')
    expect(funnel()).toHaveAttribute('aria-expanded', 'false')
    openMenu()
    expect(funnel()).toHaveAttribute('aria-expanded', 'true')
    const rows = within(menu('Locations')).getAllByRole('menuitem')
    expect(rows.map((r) => r.textContent)).toEqual(['All locations', 'Site›', 'Gate'])
    expect(item('Locations', 'All locations')).toHaveAttribute('aria-current', 'true')
    // Only a place with places inside opens a list.
    expect(item('Locations', 'Site')).toHaveAttribute('aria-haspopup', 'menu')
    expect(item('Locations', 'Gate')).not.toHaveAttribute('aria-haspopup')
  })

  it('GIVEN pointing down three levels THEN each list opens beside the last, like a desktop menu', () => {
    render(<Menu />)
    openMenu()
    fireEvent.mouseEnter(item('Locations', 'Site'))
    expect(item('Locations', 'Site')).toHaveAttribute('aria-expanded', 'true')
    fireEvent.mouseEnter(item('Places in Site', 'Store'))
    const racks = within(menu('Places in Store')).getAllByRole('menuitem')
    expect(racks.map((r) => r.textContent)).toEqual([
      'All of StoreThis place and everything inside it',
      'Rack 1',
      'Rack 2',
    ])
    expect(screen.getAllByRole('menu')).toHaveLength(3)
  })

  it('GIVEN a deep list open WHEN pointing at a sibling higher up THEN the deeper lists close', () => {
    render(<Menu />)
    openMenu()
    fireEvent.mouseEnter(item('Locations', 'Site'))
    fireEvent.mouseEnter(item('Places in Site', 'Store'))
    fireEvent.mouseEnter(item('Places in Site', 'Yard')) // Yard has nothing inside
    expect(noMenu('Places in Store')).toBeNull()
    expect(menu('Places in Site')).toBeInTheDocument()
    fireEvent.mouseEnter(item('Locations', 'Gate'))
    expect(noMenu('Places in Site')).toBeNull()
  })

  it('GIVEN a place deep inside WHEN clicked THEN it is picked and every list closes', () => {
    render(<Menu />)
    openMenu()
    fireEvent.click(item('Locations', 'Site'))
    fireEvent.click(item('Places in Site', 'Store'))
    fireEvent.click(item('Places in Store', 'Rack 2'))
    expect(changed).toHaveBeenLastCalledWith('rack2')
    expect(screen.queryByRole('menu')).toBeNull()
    expect(funnel()).toHaveAttribute('data-active', 'true')
    expect(funnel()).toHaveAttribute('title', 'Site › Store › Rack 2')
    expect(document.activeElement).toBe(funnel())
  })

  it('GIVEN a place with places inside WHEN clicked THEN it opens them instead of picking it', () => {
    render(<Menu />)
    openMenu()
    fireEvent.click(item('Locations', 'Site'))
    expect(changed).not.toHaveBeenCalled()
    expect(menu('Places in Site')).toBeInTheDocument()
  })

  it('GIVEN "All of" a place THEN picks that place, which counts everything inside it', () => {
    render(<Menu />)
    openMenu()
    fireEvent.click(item('Locations', 'Site'))
    fireEvent.click(item('Places in Site', /All of Site/))
    expect(changed).toHaveBeenLastCalledWith('site')
  })

  it('GIVEN a place picked THEN it is ticked, and the places above it are marked', () => {
    render(<Menu start="rack1" />)
    openMenu()
    expect(item('Locations', 'All locations')).not.toHaveAttribute('aria-current')
    fireEvent.mouseEnter(item('Locations', 'Site'))
    fireEvent.mouseEnter(item('Places in Site', 'Store'))
    expect(item('Places in Store', 'Rack 1')).toHaveAttribute('aria-current', 'true')
    expect(item('Places in Store', 'Rack 2')).not.toHaveAttribute('aria-current')
    // The marked path is a dot, not a tick: only Rack 1 is picked.
    expect(item('Places in Site', 'Store').querySelector('.rounded-full')).not.toBeNull()
    expect(item('Places in Site', 'Yard').querySelector('.rounded-full')).toBeNull()
  })

  it('GIVEN a place picked WHEN All locations THEN the filter is off again', () => {
    render(<Menu start="gate" />)
    openMenu()
    fireEvent.click(item('Locations', 'All locations'))
    expect(changed).toHaveBeenLastCalledWith('')
    expect(funnel()).not.toHaveAttribute('data-active')
  })

  it('GIVEN an open menu WHEN the funnel, a click outside, Escape or Tab THEN it closes', () => {
    render(<Menu />)
    openMenu()
    openMenu()
    expect(screen.queryByRole('menu')).toBeNull()
    openMenu()
    fireEvent.mouseDown(screen.getByRole('button', { name: 'Somewhere else' }))
    expect(screen.queryByRole('menu')).toBeNull()
    openMenu()
    fireEvent.keyDown(menu('Locations'), { key: 'Escape' })
    expect(screen.queryByRole('menu')).toBeNull()
    expect(document.activeElement).toBe(funnel())
    openMenu()
    fireEvent.keyDown(menu('Locations'), { key: 'Tab' })
    expect(screen.queryByRole('menu')).toBeNull()
    expect(changed).not.toHaveBeenCalled()
  })

  it('GIVEN a click inside a list (not on a place) THEN the menu stays open', () => {
    render(<Menu />)
    openMenu()
    fireEvent.mouseDown(menu('Locations'))
    expect(menu('Locations')).toBeInTheDocument()
  })

  it('GIVEN the page scrolls or the window resizes THEN the menu closes', () => {
    render(<Menu />)
    openMenu()
    fireEvent.scroll(window)
    expect(screen.queryByRole('menu')).toBeNull()
    openMenu()
    fireEvent(window, new Event('resize'))
    expect(screen.queryByRole('menu')).toBeNull()
  })

  it('GIVEN the keyboard THEN ↓ opens it, arrows, Home and End move, → opens and ← goes back', () => {
    render(<Menu />)
    fireEvent.keyDown(funnel(), { key: 'ArrowDown' })
    const top = menu('Locations')
    expect(document.activeElement).toHaveTextContent('All locations')
    fireEvent.keyDown(top, { key: 'ArrowUp' }) // wraps round to the last
    expect(document.activeElement).toHaveTextContent('Gate')
    fireEvent.keyDown(top, { key: 'Home' })
    expect(document.activeElement).toHaveTextContent('All locations')
    fireEvent.keyDown(top, { key: 'End' })
    expect(document.activeElement).toHaveTextContent('Gate')
    fireEvent.keyDown(top, { key: 'ArrowRight' }) // Gate has nothing inside
    expect(noMenu('Places in Gate')).toBeNull()
    fireEvent.keyDown(top, { key: 'ArrowUp' })
    expect(document.activeElement).toHaveTextContent('Site')
    fireEvent.keyDown(top, { key: 'ArrowRight' })
    const inside = menu('Places in Site')
    expect(document.activeElement).toHaveTextContent('All of Site')
    fireEvent.keyDown(inside, { key: 'ArrowDown' })
    expect(document.activeElement).toHaveTextContent('Store')
    fireEvent.keyDown(inside, { key: 'ArrowLeft' })
    expect(noMenu('Places in Site')).toBeNull()
    expect(document.activeElement).toHaveTextContent('Site')
    fireEvent.keyDown(top, { key: 'ArrowLeft' }) // nothing further back: stays open
    expect(menu('Locations')).toBeInTheDocument()
  })

  it('GIVEN Enter on a place THEN picks it, as a click does', () => {
    render(<Menu />)
    fireEvent.keyDown(funnel(), { key: 'ArrowDown' })
    fireEvent.keyDown(menu('Locations'), { key: 'End' })
    fireEvent.click(document.activeElement as HTMLElement, { detail: 0 })
    expect(changed).toHaveBeenLastCalledWith('gate')
  })

  it('GIVEN no room on the right THEN the next list opens to the left of its place', () => {
    vi.spyOn(window, 'innerWidth', 'get').mockReturnValue(700)
    render(<Menu />)
    openMenu()
    const site = item('Locations', 'Site')
    vi.spyOn(site, 'getBoundingClientRect').mockReturnValue(
      DOMRect.fromRect({ x: 400, y: 100, width: 248, height: 36 }),
    )
    fireEvent.mouseEnter(site)
    const left = parseFloat(menu('Places in Site').style.left)
    expect(left).toBeLessThan(400)
    expect(left + 248).toBeLessThanOrEqual(400)
  })

  it('GIVEN room on the right THEN the next list opens beside its place', () => {
    vi.spyOn(window, 'innerWidth', 'get').mockReturnValue(1600)
    render(<Menu />)
    openMenu()
    const site = item('Locations', 'Site')
    vi.spyOn(site, 'getBoundingClientRect').mockReturnValue(
      DOMRect.fromRect({ x: 400, y: 100, width: 248, height: 36 }),
    )
    fireEvent.mouseEnter(site)
    expect(parseFloat(menu('Places in Site').style.left)).toBeGreaterThanOrEqual(648)
  })

  it('GIVEN a unit with no places yet THEN only All locations is offered', () => {
    render(<Menu places={[]} />)
    openMenu()
    expect(within(menu('Locations')).getAllByRole('menuitem')).toHaveLength(1)
  })

  it('GIVEN a picked place that is not in the tree any more THEN the funnel still shows it is on', () => {
    render(<Menu start="gone" />)
    expect(funnel()).toHaveAttribute('data-active', 'true')
    expect(funnel()).toHaveAttribute('title', 'All locations')
  })
})
