"""
Job scheduler service for Muninn automation platform
"""

import logging
import atexit
import random
import threading
import time
from datetime import timedelta
from typing import Optional, Dict, Any, List
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.events import EVENT_JOB_EXECUTED, EVENT_JOB_ERROR, EVENT_JOB_MISSED
from croniter import croniter
from sqlalchemy.orm import Session

from app.extensions import db
from app.services.agent_service import AgentService
from app.utils.timezone import utcnow

logger = logging.getLogger(__name__)


class JobExecutionRateLimiter:
    """
    Rate limiter for job execution starts.

    Limits how many jobs can start per second to prevent system overload.
    Uses token bucket algorithm.
    """

    def __init__(self, max_starts_per_second=5):
        """
        Initialize rate limiter.

        Args:
            max_starts_per_second: Maximum number of job starts per second
        """
        self.max_starts_per_second = max_starts_per_second
        self.tokens = max_starts_per_second
        self.last_update = time.time()
        self.lock = threading.Lock()

    def acquire(self):
        """
        Acquire permission to start a job.
        Blocks until permission is granted.
        """
        while True:
            with self.lock:
                now = time.time()
                # Refill tokens based on time passed
                time_passed = now - self.last_update
                self.tokens = min(
                    self.max_starts_per_second,
                    self.tokens + time_passed * self.max_starts_per_second
                )
                self.last_update = now

                if self.tokens >= 1:
                    self.tokens -= 1
                    return

            # Wait a bit before trying again
            time.sleep(0.1)


# Global rate limiter instance (initialized with default, can be reconfigured)
_rate_limiter = JobExecutionRateLimiter(max_starts_per_second=5)


def execute_scheduled_job(job_id: int):
    """
    Execute a scheduled job/agent with automatic jitter and rate limiting.

    This is a module-level function (not a closure) so it can be serialized
    by APScheduler's SQLAlchemyJobStore.

    Implements Thundering Herd Prevention:
    - Automatic 0-60 second jitter (deterministic per job+hour)
    - Global rate limiting (5 starts/second by default)

    Args:
        job_id: ID of the job/agent to execute
    """
    try:
        # STEP 1: Apply jitter (0-60 seconds)
        # Use job_id + current hour as seed for deterministic jitter
        # This ensures the same job always gets the same offset within each hour
        current_hour = utcnow().replace(minute=0, second=0, microsecond=0)
        seed_value = hash((job_id, current_hour))
        random.seed(seed_value)

        # Get jitter range from scheduler config if available
        # Reference module-level scheduler directly so @patch mocking works correctly
        scheduler_instance = scheduler
        if scheduler_instance.app:
            jitter_min = scheduler_instance.app.config.get('SCHEDULER_JITTER_MIN_SECONDS', 0)
            jitter_max = scheduler_instance.app.config.get('SCHEDULER_JITTER_MAX_SECONDS', 60)
        else:
            jitter_min, jitter_max = 0, 60

        jitter_seconds = random.uniform(jitter_min, jitter_max)
        logger.debug(f"Job {job_id} applying jitter: {jitter_seconds:.2f}s")
        time.sleep(jitter_seconds)

        # STEP 2: Acquire rate limit token
        logger.debug(f"Job {job_id} acquiring rate limit token")
        _rate_limiter.acquire()

        # STEP 3: Execute job (within Flask app context)
        logger.info(f"Executing scheduled job/agent {job_id}")

        # Ensure we have an app context for database operations
        if not scheduler_instance.app:
            logger.error("Scheduler not initialized with Flask app")
            return

        with scheduler_instance.app.app_context():
            # Honour `flask scheduler-stop` (checked after jitter so a pause
            # issued during the delay still applies)
            from app.services.scheduler_control import is_paused
            if is_paused():
                logger.info(f"Scheduled execution paused; skipping job/agent {job_id}")
                return

            # Get job from database
            from app.models import Job
            job = db.session.get(Job, job_id)
            if not job:
                logger.error(f"Job/Agent {job_id} not found")
                return

            # Run the agent using the agent service
            result = scheduler_instance.agent_service.run_agent(
                agent_id=job_id,
                manual=False,
                propagate=True  # Auto-propagate events
            )

            if result['success']:
                logger.info(
                    f"Scheduled agent {job_id} completed successfully, "
                    f"created {result.get('events_created', 0)} events"
                )
                if 'propagation_stats' in result:
                    stats = result['propagation_stats']
                    logger.info(
                        f"Event propagation: {stats['events_propagated']} events propagated, "
                        f"{stats['agents_executed']} agents executed"
                    )
            else:
                logger.error(f"Scheduled agent {job_id} failed: {result.get('error', 'Unknown error')}")

    except Exception as e:
        logger.error(f"Error executing scheduled job/agent {job_id}: {e}", exc_info=True)


def _propagate_event(event_id: int) -> None:
    """Send a stored event to the agents linked after its source agent."""
    from app.models import Event
    from app.services.event_service import EventService
    event = db.session.get(Event, event_id)
    if not event:
        logger.error(f"Event {event_id} not found; nothing to propagate")
        return
    EventService(db.session).propagate_events([event])


def execute_event_propagation(event_id: int):
    """Background job: propagate one stored event (module-level so it can be serialized)."""
    try:
        if not scheduler.app:
            logger.error("Scheduler not initialized with Flask app")
            return
        with scheduler.app.app_context():
            _propagate_event(event_id)
    except Exception as e:
        logger.error(f"Error propagating event {event_id}: {e}", exc_info=True)


def execute_health_sweep():
    """Periodic health sweep — recomputes status for all active agents."""
    try:
        scheduler_instance = scheduler
        if not scheduler_instance.app:
            return
        with scheduler_instance.app.app_context():
            # While scheduled runs are paused agents naturally go stale;
            # sweeping would raise false staleness alerts.
            from app.services.scheduler_control import is_paused
            if is_paused():
                logger.info("Scheduled execution paused; skipping health sweep")
                return
            from app.services.health_service import sweep_all_agents
            count = sweep_all_agents()
            logger.info(f"Health sweep completed: {count} agents evaluated")
    except Exception as e:
        logger.error(f"Health sweep failed: {e}", exc_info=True)


class JobScheduler:
    """Robust job scheduler using APScheduler."""

    def __init__(self, app=None):
        self.app = app
        self.scheduler = None
        self.agent_service = None

        if app:
            self.init_app(app)

    def init_app(self, app, paused=False):
        """Initialize scheduler with Flask app.

        With ``paused=True`` the scheduler is started with its jobstore attached
        but never executes jobs.  Used for one-off CLI processes (``flask db
        upgrade``, ``flask seed-db``...) so they can read/write scheduled jobs
        without running agents alongside the real server.
        """
        self.app = app
        self.agent_service = AgentService(db.session)

        # Reconfigure global rate limiter with app config
        global _rate_limiter
        max_starts = app.config.get('SCHEDULER_MAX_STARTS_PER_SECOND', 5)
        _rate_limiter = JobExecutionRateLimiter(max_starts_per_second=max_starts)
        logger.info(f"Initialized scheduler rate limiter: {max_starts} starts/second")

        # Setup scheduler (creates BackgroundScheduler instance)
        self._setup_scheduler()

        # Configure PostgreSQL jobstore using app's database URL
        database_url = app.config['SQLALCHEMY_DATABASE_URI']
        jobstore = SQLAlchemyJobStore(url=database_url, tablename='apscheduler_jobs')
        self.scheduler.add_jobstore(jobstore, 'default')

        # Start scheduler in production, but not during testing
        if not app.config.get('TESTING', False):
            self.start(paused=paused)

        # Register cleanup function
        atexit.register(self.shutdown)

    def _setup_scheduler(self):
        """Setup the APScheduler instance."""
        # Configure executors
        executors = {
            'default': ThreadPoolExecutor(max_workers=20),
            'high_priority': ThreadPoolExecutor(max_workers=10)
        }

        # Configure job defaults
        job_defaults = {
            'coalesce': True,  # Only run the latest version of a job
            'max_instances': 3,  # Maximum 3 instances of a job can run simultaneously
            'misfire_grace_time': 300  # 5 minutes grace time for missed jobs
        }

        # Create scheduler without jobstores (will be added in init_app)
        self.scheduler = BackgroundScheduler(
            executors=executors,
            job_defaults=job_defaults,
            timezone=self._system_timezone()
        )

        # Add event listeners
        self.scheduler.add_listener(self._job_executed, EVENT_JOB_EXECUTED)
        self.scheduler.add_listener(self._job_error, EVENT_JOB_ERROR)
        self.scheduler.add_listener(self._job_missed, EVENT_JOB_MISSED)
    
    def _system_timezone(self):
        """Instance default timezone from app config (TIMEZONE), else UTC."""
        from app.utils.timezone import resolve_timezone, DEFAULT_TIMEZONE
        name = (self.app.config.get('TIMEZONE') if self.app else None) or DEFAULT_TIMEZONE
        return resolve_timezone(name)

    def _job_timezone(self, job):
        """Timezone a job's cron expression is evaluated in: owner's preference, else system."""
        from app.utils.timezone import is_valid_timezone, resolve_timezone
        pref = getattr(getattr(job, 'user', None), 'timezone', None)
        if pref and is_valid_timezone(pref):
            return resolve_timezone(pref)
        return self._system_timezone()

    def start(self, paused=False):
        """Start the scheduler (``paused=True``: jobstore only, no execution)."""
        if self.scheduler and not self.scheduler.running:
            self.scheduler.start(paused=paused)
            if paused:
                logger.info("Job scheduler started in paused mode (no jobs will execute)")
                return
            logger.info("Job scheduler started")

            # Load existing scheduled jobs from database
            self._load_scheduled_jobs()
    
    def stop(self):
        """Stop the scheduler."""
        if self.scheduler and self.scheduler.running:
            self.scheduler.shutdown(wait=True)
            logger.info("Job scheduler stopped")
    
    def shutdown(self):
        """Shutdown the scheduler."""
        self.stop()
    
    def _load_scheduled_jobs(self):
        """Load scheduled jobs from the database."""
        if not self.app:
            return

        # Register the hourly health sweep
        try:
            from app.constants import HEALTH_SWEEP_INTERVAL_MINUTES
            self.scheduler.add_job(
                func='app.scheduler.scheduler:execute_health_sweep',
                trigger=IntervalTrigger(minutes=HEALTH_SWEEP_INTERVAL_MINUTES),
                id='health_sweep',
                name='Agent Health Sweep',
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
            logger.info(f"Health sweep scheduled every {HEALTH_SWEEP_INTERVAL_MINUTES} minutes")
        except Exception as e:
            logger.error(f"Failed to schedule health sweep: {e}")

        with self.app.app_context():
            try:
                # Get all active jobs with scheduling enabled
                from app.models import Job
                scheduled_jobs = db.session.query(Job).filter(
                    Job.is_active == True,
                    Job.schedule_enabled == True,
                    Job.schedule_cron.isnot(None)
                ).all()

                for job in scheduled_jobs:
                    try:
                        self.schedule_job(job.id, job.schedule_cron, replace_existing=True)
                        logger.info(f"Loaded scheduled job: {job.name} (ID: {job.id})")
                    except Exception as e:
                        logger.error(f"Failed to load scheduled job {job.id}: {e}")

            except Exception as e:
                logger.error(f"Failed to load scheduled jobs: {e}")
    
    def propagate_event(self, event_id: int) -> None:
        """
        Propagate a stored event downstream without blocking the caller.

        Runs as a one-off job in the persistent jobstore, so it survives a
        restart. If the scheduler is not running (e.g. in tests), propagates
        immediately instead.

        Args:
            event_id: ID of a committed event
        """
        if self.scheduler and self.scheduler.running:
            self.scheduler.add_job(
                func='app.scheduler.scheduler:execute_event_propagation',
                args=[event_id],
                id=f'event_{event_id}',
                name=f'Propagate event {event_id}',
                replace_existing=True,
                misfire_grace_time=None,  # Run however late, e.g. after downtime
            )
        else:
            _propagate_event(event_id)

    def schedule_job(self, job_id: int, cron_expression: str,
                    replace_existing: bool = True) -> bool:
        """
        Schedule a job to run based on cron expression.

        Args:
            job_id: ID of the job to schedule
            cron_expression: Cron expression (e.g., '0 */6 * * *' for every 6 hours)
            replace_existing: Whether to replace existing job with same ID

        Returns:
            True if scheduled successfully, False otherwise
        """
        if not self.scheduler:
            logger.error("Scheduler not initialized")
            return False
        try:
            # Validate cron expression
            if not self._validate_cron_expression(cron_expression):
                logger.error(f"Invalid cron expression: {cron_expression}")
                return False
            
            # Get job details
            job = self._get_job(job_id)
            if not job:
                logger.error(f"Job {job_id} not found")
                return False

            # Schedule the job using module-level function (serializable)
            job_name = f"job_{job_id}"
            tz = self._job_timezone(job)
            trigger = CronTrigger.from_crontab(cron_expression, timezone=tz)

            self.scheduler.add_job(
                func='app.scheduler.scheduler:execute_scheduled_job',
                trigger=trigger,
                args=[job_id],  # Pass job_id as argument
                id=job_name,
                name=f"Scheduled: {job.name}",
                replace_existing=replace_existing,
                max_instances=1,
                coalesce=True
            )
            
            # Update job's next scheduled run
            self._update_next_scheduled_run(job_id, cron_expression, tz)

            logger.info(f"Scheduled job {job_id} with cron: {cron_expression} [{tz.key}] (auto-jitter: 0-60s, rate-limited: 5/sec)")
            return True
            
        except Exception as e:
            logger.error(f"Failed to schedule job {job_id}: {e}")
            return False
    
    def reschedule_user_jobs(self, user_id: int) -> int:
        """Re-register all of a user's cron-scheduled agents (e.g. after a timezone change).

        Returns the number of jobs rescheduled.
        """
        if not self.scheduler:
            return 0
        from app.models import Job
        jobs = db.session.query(Job).filter(
            Job.user_id == user_id,
            Job.is_active == True,
            Job.schedule_enabled == True,
            Job.schedule_cron.isnot(None),
        ).all()
        count = 0
        for job in jobs:
            if self.schedule_job(job.id, job.schedule_cron, replace_existing=True):
                count += 1
        return count

    def schedule_interval_job(self, job_id: int, interval_minutes: int,
                            replace_existing: bool = True) -> bool:
        """
        Schedule a job to run at regular intervals.

        Args:
            job_id: ID of the job to schedule
            interval_minutes: Interval in minutes
            replace_existing: Whether to replace existing job with same ID

        Returns:
            True if scheduled successfully, False otherwise
        """
        if not self.scheduler:
            logger.error("Scheduler not initialized")
            return False
        try:
            # Get job details
            job = self._get_job(job_id)
            if not job:
                logger.error(f"Job {job_id} not found")
                return False

            # Schedule the job using module-level function (serializable)
            job_name = f"job_{job_id}"
            trigger = IntervalTrigger(minutes=interval_minutes)

            self.scheduler.add_job(
                func='app.scheduler.scheduler:execute_scheduled_job',
                trigger=trigger,
                args=[job_id],  # Pass job_id as argument
                id=job_name,
                name=f"Interval: {job.name}",
                replace_existing=replace_existing,
                max_instances=1,
                coalesce=True
            )
            
            logger.info(f"Scheduled job {job_id} with interval: {interval_minutes} minutes")
            return True
            
        except Exception as e:
            logger.error(f"Failed to schedule interval job {job_id}: {e}")
            return False
    
    def unschedule_job(self, job_id: int) -> bool:
        """
        Unschedule a job.

        Args:
            job_id: ID of the job to unschedule

        Returns:
            True if unscheduled successfully, False otherwise
        """
        if not self.scheduler:
            logger.error("Scheduler not initialized")
            return False
        try:
            job_name = f"job_{job_id}"
            self.scheduler.remove_job(job_name)
            
            # Update job's scheduling status
            self._update_job_scheduling_status(job_id, enabled=False)
            
            logger.info(f"Unscheduled job {job_id}")
            return True
            
        except Exception as e:
            logger.error(f"Failed to unschedule job {job_id}: {e}")
            return False
    
    def get_scheduled_jobs(self) -> List[Dict[str, Any]]:
        """Get list of all scheduled jobs."""
        if not self.scheduler:
            return []
        jobs = []
        for job in self.scheduler.get_jobs():
            job_info = {
                'id': job.id,
                'name': job.name,
                'next_run_time': job.next_run_time.strftime('%Y-%m-%d %H:%M:%S') if job.next_run_time else None,
                'trigger': str(job.trigger),
                'job_id': self._extract_job_id_from_name(job.id)
            }
            jobs.append(job_info)
        return jobs
    
    def get_job_status(self, job_id: int) -> Optional[Dict[str, Any]]:
        """Get status of a scheduled job."""
        if not self.scheduler:
            return {'scheduled': False}
        job_name = f"job_{job_id}"
        try:
            job = self.scheduler.get_job(job_name)
            if job:
                return {
                    'id': job.id,
                    'name': job.name,
                    'next_run_time': job.next_run_time.strftime('%Y-%m-%d %H:%M:%S') if job.next_run_time else None,
                    'trigger': str(job.trigger),
                    'scheduled': True
                }
            else:
                return {'scheduled': False}
        except Exception as e:
            logger.error(f"Failed to get job status for {job_id}: {e}")
            return None
    
    def _get_job(self, job_id: int):
        """Get job from database."""
        from app.models import Job
        return db.session.get(Job, job_id)
    
    def _validate_cron_expression(self, cron_expression: str) -> bool:
        """Validate cron expression."""
        try:
            croniter(cron_expression)
            return True
        except Exception:
            return False
    
    def _update_next_scheduled_run(self, job_id: int, cron_expression: str, tz=None):
        """Update the next scheduled run time for a job (stored as naive UTC)."""
        try:
            from app.models import Job
            from app.utils.timezone import next_cron_run
            job = db.session.get(Job, job_id)
            if job:
                # Calculate next run time in the job's timezone
                now = utcnow()
                next_run = next_cron_run(cron_expression, tz or self._job_timezone(job), now)

                job.next_scheduled_run = next_run
                job.last_scheduled_run = now
                db.session.commit()
                
        except Exception as e:
            logger.error(f"Failed to update next scheduled run for job {job_id}: {e}")
    
    def _update_job_scheduling_status(self, job_id: int, enabled: bool):
        """Update job scheduling status in database."""
        try:
            from app.models import Job
            job = db.session.get(Job, job_id)
            if job:
                job.schedule_enabled = enabled
                if not enabled:
                    job.next_scheduled_run = None
                db.session.commit()
                
        except Exception as e:
            logger.error(f"Failed to update scheduling status for job {job_id}: {e}")
    
    def _extract_job_id_from_name(self, job_name: str) -> Optional[int]:
        """Extract job ID from scheduler job name."""
        try:
            if job_name.startswith('job_'):
                return int(job_name[4:])
        except ValueError:
            pass
        return None
    
    def _job_executed(self, event):
        """Handle job executed event."""
        logger.info(f"Job {event.job_id} executed successfully")
    
    def _job_error(self, event):
        """Handle job error event."""
        logger.error(f"Job {event.job_id} failed: {event.exception}")
    
    def _job_missed(self, event):
        """Handle job missed event."""
        logger.warning(f"Job {event.job_id} missed execution")


# Global scheduler instance
scheduler = JobScheduler()
