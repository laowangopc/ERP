"""Per-owner-process signature time: no rollback and real elapsed expiry.

Only authentication timestamps use this logical clock. Business dates and the
OS clock are unchanged. Restart creates a new clock and no live sessions survive.
Forward wall-clock corrections remain conservative and can expire old tokens.
"""
from threading import RLock
from time import monotonic

from itsdangerous import URLSafeTimedSerializer
from itsdangerous.timed import TimestampSigner


class SignatureClock:
    def __init__(self):
        self.lock=RLock()
        self._logical=None
        self._tick=None

    @staticmethod
    def monotonic_time():
        return monotonic()

    def timestamp(self,wall_timestamp):
        with self.lock:
            tick=monotonic()
            logical=float(wall_timestamp)
            if self._tick is not None:
                logical=max(logical,self._logical+max(0.0,tick-self._tick))
            self._logical,self._tick=logical,tick
            return int(logical)


class StableTimestampSigner(TimestampSigner):
    def __init__(self,*args,clock,**kwargs):
        super().__init__(*args,**kwargs)
        self.clock=clock

    def get_timestamp(self):
        # Keep the native signature verification, future rejection and max_age.
        # Calling the native method also preserves explicit expiry test hooks.
        return self.clock.timestamp(super().get_timestamp())


def serializer(secret,clock):
    return URLSafeTimedSerializer(secret,signer=StableTimestampSigner,signer_kwargs={'clock':clock})
