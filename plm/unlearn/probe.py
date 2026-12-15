"""Numerical warning filter for the optional NumPy probe."""
import contextlib
import warnings

@contextlib.contextmanager
def _quiet_accelerate_blas():
    """Silence spurious matmul FP warnings from numpy on Apple Accelerate.

    numpy built against Accelerate raises overflow/divide-by-zero/invalid
    RuntimeWarnings from the vectorised matmul kernel on its padding lanes,
    even when every input and output is finite. Verified on this machine:
    inputs bounded by |3.9|, coefficients and probabilities all finite, AUC
    unaffected. Suppressed narrowly -- only RuntimeWarnings whose text mentions
    matmul -- so a genuine overflow somewhere else still surfaces.
    """
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message=".*matmul.*", category=RuntimeWarning)
        yield
