import { useState, type ReactNode } from 'react'
import {
  Activity, Layers, Package, ShieldAlert, Code2, Key, Settings2, PanelLeft,
  Plus, LogOut, Menu, X, ChevronRight, ChevronsUpDown,
} from 'lucide-react'
import type { Project } from '../lib/api'
import { Brand } from './Brand'
import { Dialog } from './Dialog'
import './workspace.css'

const sections = [
  { id: 'incidents', title: 'Runtime incidents', icon: Activity },
  { id: 'structure', title: 'Structure', icon: Layers },
  { id: 'libraries', title: 'Libraries', icon: Package },
  { id: 'security', title: 'Security', icon: ShieldAlert },
  { id: 'findings', title: 'Code analysis', icon: Code2 },
  { id: 'apikeys', title: 'API keys & telemetry', icon: Key },
  { id: 'ai', title: 'AI settings', icon: Settings2 },
] as const

export type Section = typeof sections[number]['id']

type Props = {
  projects: Project[]
  project: Project | null
  selectProject: (project: Project) => void
  createProject: () => void
  logout: () => void
  active: Section
  navigate: (section: Section) => void
  badges: Partial<Record<Section, string | undefined>>
  children: ReactNode
}

export function ProjectShell({ projects, project, selectProject, createProject, logout, active, navigate, badges, children }: Props) {
  const [collapsed, setCollapsed] = useState(false)
  const [open, setOpen] = useState(false)
  const current = sections.find(section => section.id === active)!
  const signOut = (
    <button id="logout-btn" className="sign-out" title="Sign out" aria-label="Sign out" onClick={logout}>
      <LogOut size={16} /><span>Sign out</span>
    </button>
  )
  const links = (
    <nav aria-label="Project navigation">
      {sections.map(({ id, icon: Icon, title }) => (
        <button key={id} title={title} aria-label={title} aria-current={active === id ? 'page' : undefined}
          onClick={() => { navigate(id); setOpen(false) }}>
          <Icon size={16} />
          <span>{title}</span>
          {badges[id] && <small>{badges[id]}</small>}
        </button>
      ))}
    </nav>
  )

  return (
    <div className={collapsed ? 'console collapsed' : 'console'}>
      <a className="skip-link" href="#workspace">Skip to content</a>
      <header className="topbar">
        <button className="mobile-trigger" aria-label="Open navigation" aria-expanded={open} onClick={() => setOpen(true)}>
          <Menu size={19} />
        </button>
        <Brand />
        {project && (
          <label className="switcher">
            <select aria-label="Switch project" value={project.id} onChange={event => {
              const next = projects.find(item => item.id === Number(event.target.value))
              if (next) selectProject(next)
            }}>
              {projects.map(item => <option value={item.id} key={item.id}>{item.name}</option>)}
            </select>
            <ChevronsUpDown size={14} />
          </label>
        )}
        <button id="create-project-btn" className="btn-outline ml-auto" aria-label="New project" onClick={createProject}>
          <Plus size={16} /><span>New project</span>
        </button>
      </header>
      <aside className="rail">
        <div className="rail-head">
          <span>Project</span>
          <button aria-expanded={!collapsed} aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
            onClick={() => setCollapsed(!collapsed)}><PanelLeft size={16} /></button>
        </div>
        {links}
        {!open && signOut}
      </aside>
      {open && (
        <Dialog variant="menu" label="Project menu" onDismiss={() => setOpen(false)}>
          <div className="rail-head">
            <span>Project</span>
            <button aria-label="Close navigation" onClick={() => setOpen(false)}><X size={18} /></button>
          </div>
          {links}
          {signOut}
        </Dialog>
      )}
      <main id="workspace" className="workspace">
        <div className="crumbs" aria-label="Breadcrumb">
          <span>{project?.name ?? 'Projects'}</span><ChevronRight size={14} />{current.title}
        </div>
        <h1>{current.title}</h1>
        {children}
      </main>
    </div>
  )
}
