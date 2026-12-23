Static assets served at the site root by Next.js.

There are none: the icons come from `lucide-react`. The directory is tracked because `frontend/Dockerfile` copies
`/app/public` into the runtime stage. Without it the image build fails at that COPY step.
