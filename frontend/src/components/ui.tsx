import type { ButtonHTMLAttributes, HTMLAttributes, ReactNode } from 'react'
import { ArrowRight, FileSearch2 } from 'lucide-react'

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & { variant?: 'primary' | 'secondary' | 'quiet'; size?: 'default' | 'small'; icon?: ReactNode }

export function Button({ variant = 'primary', size = 'default', icon, className = '', children, ...props }: ButtonProps) {
  return <button className={`ui-button ui-button-${variant} ui-button-${size} ${className}`} {...props}>{icon}{children}</button>
}

export function Surface({ className = '', ...props }: HTMLAttributes<HTMLElement>) {
  return <section className={`ui-surface ${className}`} {...props} />
}

export function Badge({ tone = 'neutral', children }: { tone?: 'neutral' | 'positive' | 'warning' | 'danger' | 'navy'; children: ReactNode }) {
  return <span className={`ui-badge ui-badge-${tone}`}>{children}</span>
}

export function PageHeader({ eyebrow, title, description, action }: { eyebrow?: string; title: string; description?: string; action?: ReactNode }) {
  return <header className="ui-page-header"><div>{eyebrow && <p className="eyebrow">{eyebrow}</p>}<h1>{title}</h1>{description && <p>{description}</p>}</div>{action}</header>
}

export function EmptyState({ title, description, action }: { title: string; description: string; action?: ReactNode }) {
  return <div className="ui-empty-state"><span className="ui-empty-icon"><FileSearch2 size={21} /></span><strong>{title}</strong><p>{description}</p>{action}</div>
}

export function SectionLink({ href, children }: { href: string; children: ReactNode }) {
  return <a className="ui-section-link" href={href}>{children}<ArrowRight size={15} /></a>
}
