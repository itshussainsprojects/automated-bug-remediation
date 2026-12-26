import type { ReactNode } from 'react'
import { FileCode2, PackageSearch, Files, GitPullRequest, ShieldCheck } from 'lucide-react'
import { Brand } from './Brand'
import './auth.css'

const stages = [
  { icon: FileCode2, label: 'Source analysis' },
  { icon: PackageSearch, label: 'Dependency audit' },
  { icon: Files, label: 'Context retrieval' },
  { icon: GitPullRequest, label: 'Patch generation' },
  { icon: ShieldCheck, label: 'Static verification' },
]

export function AuthLayout({ title, children }: { title: string; children: ReactNode }) {
  return (
    <main className="auth-layout">
      <div className="auth-entry">
        <Brand />
        <div className="auth-form">
          <h1>{title}</h1>
          {children}
        </div>
      </div>
      <aside className="workflow" aria-label="Diagnostic workflow">
        <svg width="100%" height="100%" aria-hidden="true">
          <pattern id="grid" width="40" height="40" patternUnits="userSpaceOnUse">
            <path d="M40 0H0V40" stroke="#222" fill="none" />
          </pattern>
          <rect width="100%" height="100%" fill="url(#grid)" />
        </svg>
        <figure>
          <figcaption>Diagnostic workflow</figcaption>
          <ol>
            {stages.map(({ icon: Icon, label }, i) => (
              <li key={label} style={{ animationDelay: i * 800 + 'ms' }}>
                <Icon size={18} aria-hidden="true" />
                {label}
                <span>0{i + 1}</span>
              </li>
            ))}
          </ol>
        </figure>
      </aside>
    </main>
  )
}
