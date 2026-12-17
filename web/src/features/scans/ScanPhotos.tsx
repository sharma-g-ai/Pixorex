import { useState } from 'react'
import { PhotoViewer } from '../../components/PhotoViewer'
import type { Photo } from './photos'

/** The scan's photos: one large, the others as small buttons under it. Click to zoom. */
export function ScanPhotos({ photos }: { photos: Photo[] }) {
  const [shown, setShown] = useState(0)
  const [open, setOpen] = useState(false)
  const photo = photos[shown]
  if (!photo) {
    return (
      <div className="flex h-75 items-center justify-center rounded-xl bg-ink text-small text-white/70">
        No image available
      </div>
    )
  }
  return (
    <div className="flex flex-col gap-2">
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-label={`Open image ${photo.no} of ${photos.length}`}
        className="relative block w-full cursor-zoom-in overflow-hidden rounded-xl bg-ink"
      >
        <PhotoImage
          key={photo.url}
          src={photo.url}
          alt={`Image ${photo.no} of ${photos.length}`}
          className="h-75 w-full object-contain"
        />
        <span className="absolute right-2.5 bottom-2.5 rounded-full bg-ink/60 px-2.5 py-1 text-meta font-semibold text-white">
          Image {photo.no} of {photos.length} · click to zoom
        </span>
      </button>
      {open && <PhotoViewer photos={photos} start={shown} onClose={() => setOpen(false)} />}
      {photos.length > 1 && (
        <div className="flex gap-2">
          {photos.map((p, i) => (
            <button
              key={p.no}
              type="button"
              aria-label={`Show image ${p.no}`}
              aria-pressed={i === shown}
              onClick={() => setShown(i)}
              className={`size-16 overflow-hidden rounded-lg border-2 ${i === shown ? 'border-brand-navy' : 'border-transparent'}`}
            >
              <img src={p.url} alt="" className="size-full object-cover" />
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

/**
 * A signed photo: a loading note while it arrives, and a message instead of a broken image
 * if it can't be loaded (for example the 15-minute link ran out). Render with a key on the
 * url so a new photo starts from loading again.
 */
function PhotoImage({ src, alt, className }: { src: string; alt: string; className: string }) {
  const [state, setState] = useState<'loading' | 'loaded' | 'failed'>('loading')
  return (
    <>
      {state === 'loading' && (
        <div
          role="status"
          className="absolute inset-0 flex items-center justify-center text-small text-white/70"
        >
          Loading image…
        </div>
      )}
      {state === 'failed' ? (
        <div
          role="alert"
          className="flex h-75 items-center justify-center px-4 text-center text-small text-white/70"
        >
          We couldn't load this image. Refresh the page to get a new link.
        </div>
      ) : (
        <img
          src={src}
          alt={alt}
          className={`${className} ${state === 'loaded' ? '' : 'invisible'}`}
          onLoad={() => setState('loaded')}
          onError={() => setState('failed')}
        />
      )}
    </>
  )
}
