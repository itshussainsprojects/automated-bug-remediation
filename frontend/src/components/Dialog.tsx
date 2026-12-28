import { useEffect, useRef, type ReactNode } from 'react'

type Props = {
  label: string
  children: ReactNode
  onDismiss?: () => void
  variant?: 'modal' | 'drawer' | 'menu'
}

export function Dialog({ label, children, onDismiss, variant = 'modal' }: Props) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    return () => dialog.close()
  }, [])

  return (
    <dialog ref={ref} aria-label={label} className={variant}
      onCancel={event => {
        event.preventDefault()
        onDismiss?.()
      }}
      onClick={event => {
        if (event.target === event.currentTarget) onDismiss?.()
      }}>
      {children}
    </dialog>
  )
}
