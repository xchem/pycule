PyCule
==============================
[//]: # (Badges)
[![PyPI version](https://badge.fury.io/py/PyCule.svg)](https://badge.fury.io/py/PyCule)

Wrapper to access the MCule and Enamine APIs

## Enamine

`EnamineWrapper` talks to the current [EnamineStore API](https://enaminestore.com/documentation)
(JWT-based auth, `/api/v2` endpoints). Authentication, token refresh and HTTP 429
(rate limit) retries with backoff are all handled transparently.

```python
from pycule import EnamineWrapper

enamine = EnamineWrapper(email="you@example.com", password="your-password")

# Exact-match searches (synchronous). Accept a single identifier or a list -
# lists are automatically split into batches of `batch_size` (default 2000,
# Enamine's documented recommendation for the Code Search endpoint).
enamine.compoundidsearch(["EN300-17264", "EN300-456830", "Z234859494"])
enamine.cassearch(["110-86-1", "91-17-8"], catalog="building-blocks")
enamine.mfcdsearch(["MFCD00011732"], catalog="building-blocks")

# Exact SMILES search (asynchronous "delayed result", polled to completion).
enamine.exactsearch(["C=1C=CN=CC1", "CC(N)=O"], catalog="building-blocks")

# Substructure/similarity searches only accept a single query SMILES per call.
enamine.substructuresearch("CC(N)=O", catalog="building-blocks")
enamine.similaritysearch("CC(N)=O", catalog="building-blocks", similarity_value=0.8)
```

Valid `catalog` values: `"building-blocks"`, `"screening-compounds"`,
`"made-building-blocks"`, `"real"`, `"bioactive-compounds"`.

Enamine does not currently publish its API rate limits. Rather than guessing,
requests are retried with exponential backoff when an HTTP 429 is received; once
the real limits are known, this can be tightened up in
[`pycule/decorators.py`](pycule/decorators.py).
