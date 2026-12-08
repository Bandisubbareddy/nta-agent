"""Production entry point:  gunicorn -c gunicorn.conf.py wsgi:app

ONE worker process only: the collectors (pollers, trap/syslog listeners) and the
live alert state live inside the process, so a second worker would duplicate
every poll and every alert. Concurrency comes from threads instead."""
import app as _nta

app = _nta.app
_nta._start_collectors()
