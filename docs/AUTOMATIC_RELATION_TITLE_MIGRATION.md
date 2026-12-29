# Automatic relation titles after a wiki cleanup

This change is part of #356 and wikidebates/wikidebates-core#479.
For a generated English relation to a reused argument, a generic
`equivalent_existing` decision alone remains insufficient to omit an
explicit equal displayed title. The canonical target must be supported by
a unique bilingual import with matching requested/canonical title, empty
redirect chain, positive matching revision, exact imported argument path and
matching content hash. Otherwise preserve the explicit label. This applies to
progressive, reconstructed-insertion and complete bilingual rendering.

The French historical-label guard is unchanged. Existing English pages
reused as whole pages are not reconstructed by this change. A distinct or
uncertain contextual label is preserved. No source receipt or historical
import is modified. Older packages without that bilingual evidence remain
conservative.

This is a local rendering improvement, not a live target attestation or
authorization to publish. Prior to the coordinated production migration,
inventory active workspaces and reconcile stale imported source revisions
using genuine revision and content evidence, not rewritten receipts.
