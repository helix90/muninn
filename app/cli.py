"""
CLI commands for Muninn
"""

import click
from flask.cli import with_appcontext
from app.extensions import db
from app.models import User, Job, JobRun, JobChain
from werkzeug.security import generate_password_hash
from sqlalchemy import text
import json


@click.command('init-db')
@with_appcontext
def init_db_command():
    """Initialize the database by running all migrations.

    Uses Alembic rather than db.create_all() so the schema is recorded in
    alembic_version and later `flask db upgrade` runs apply cleanly.
    """
    from flask_migrate import upgrade
    try:
        click.echo('Running database migrations...')
        upgrade()
        click.echo('Database initialized successfully!')
    except Exception as e:
        click.echo(f'Error initializing database: {e}', err=True)
        raise click.Abort()


@click.command('seed-db')
@click.option('--username', default='admin', show_default=True, help='Username for the sample user')
@click.option('--email', default='admin@muninn.local', show_default=True, help='Email for the sample user')
@click.option('--password', default=None,
              help='Password for the sample user (default: randomly generated and printed once)')
@with_appcontext
def seed_db_command(username, email, password):
    """Seed the database with sample data."""
    import secrets
    try:
        if User.query.filter_by(username=username).first():
            click.echo(f'User {username} already exists; not seeding.', err=True)
            raise click.Abort()

        generated = password is None
        if generated:
            password = secrets.token_urlsafe(12)

        click.echo('Seeding database with sample data...')

        # Create sample user
        user = User(username=username, email=email, password=password)
        db.session.add(user)
        db.session.flush()  # Get the user ID
        
        # Create sample jobs
        job1 = Job(
            name='Sample RSS Feed',
            job_type='rss_agent',
            config={'feed_url': 'https://example.com/feed.xml'},
            user_id=user.id
        )

        job2 = Job(
            name='Sample Formatter',
            job_type='template_agent',
            config={'template': '{{ title }} - {{ link }}', 'output_field': 'formatted'},
            user_id=user.id
        )

        db.session.add_all([job1, job2])
        db.session.flush()
        
        # Create sample job runs
        job_run1 = JobRun(
            job_id=job1.id,
            status='completed',
            input_data={'file_path': '/data/input.csv'}
        )
        job_run1.output_data = {'processed_records': 1500, 'file_path': '/data/output.json'}
        job_run1.mark_completed()
        
        job_run2 = JobRun(
            job_id=job2.id,
            status='failed',
            input_data={'job_id': job1.id}
        )
        job_run2.error_message = 'SMTP server unavailable'
        job_run2.mark_failed('SMTP server unavailable')
        
        db.session.add_all([job_run1, job_run2])
        
        # Create sample job chain
        job_chain = JobChain(
            parent_job_id=job1.id,
            child_job_id=job2.id,
            condition_config={
                'trigger_on': 'success',
                'delay_seconds': 30
            }
        )
        db.session.add(job_chain)
        
        db.session.commit()
        click.echo('Database seeded successfully!')
        if generated:
            click.echo(f'Sample user: {username} / password: {password}')
            click.echo('This password is shown only once. Change it under Settings after logging in.')

    except click.Abort:
        raise
    except Exception as e:
        db.session.rollback()
        click.echo(f'Error seeding database: {e}', err=True)
        raise click.Abort()


@click.command('reset-db')
@with_appcontext
def reset_db_command():
    """Reset the database (drop every table and re-run all migrations)."""
    if click.confirm('This will delete ALL data. Are you sure?'):
        from flask_migrate import upgrade
        from sqlalchemy import MetaData
        try:
            click.echo('Dropping all database tables...')
            # Reflect so non-model tables (alembic_version, apscheduler_jobs,
            # legacy tables) are dropped too; otherwise migrations can't replay.
            meta = MetaData()
            meta.reflect(bind=db.engine)
            meta.drop_all(bind=db.engine)
            with db.engine.begin() as conn:
                conn.execute(text('DROP TYPE IF EXISTS job_type_enum'))
            click.echo('Re-running migrations...')
            upgrade()
            click.echo('Database reset successfully!')
        except Exception as e:
            click.echo(f'Error resetting database: {e}', err=True)
            raise click.Abort()


@click.command('db-status')
@with_appcontext
def db_status_command():
    """Check database connection and table status."""
    try:
        # Test connection
        db.session.execute(text('SELECT 1'))
        click.echo('✓ Database connection: OK')
        
        # Check tables
        inspector = db.inspect(db.engine)
        tables = inspector.get_table_names()
        click.echo(f'✓ Database tables: {len(tables)} found')
        
        for table in tables:
            row_count = db.session.execute(text(f'SELECT COUNT(*) FROM {table}')).scalar()
            click.echo(f'  - {table}: {row_count} rows')
            
    except Exception as e:
        click.echo(f'✗ Database error: {e}', err=True)
        raise click.Abort()


@click.command('create-user')
@click.option('--username', required=True, help='Username for the new user')
@click.option('--email', required=True, help='Email for the new user')
@click.option('--password', required=True, help='Password for the new user')
@with_appcontext
def create_user_command(username, email, password):
    """Create a new user."""
    try:
        # Check if user already exists
        existing_user = User.query.filter_by(username=username).first()
        if existing_user:
            click.echo(f'User {username} already exists!', err=True)
            return
        
        # Create new user
        user = User(username=username, email=email, password=password)
        db.session.add(user)
        db.session.commit()
        
        click.echo(f'User {username} created successfully!')
        
    except Exception as e:
        db.session.rollback()
        click.echo(f'Error creating user: {e}', err=True)
        raise click.Abort()


@click.command('scheduler-status')
@with_appcontext
def scheduler_status_command():
    """Check scheduler status and list scheduled jobs."""
    try:
        from app.scheduler import scheduler
        
        from apscheduler.schedulers.base import STATE_PAUSED

        click.echo('Scheduler Status:')
        click.echo(f'  Running: {scheduler.scheduler.running if scheduler.scheduler else False}')
        if scheduler.scheduler and scheduler.scheduler.state == STATE_PAUSED:
            click.echo('  (paused CLI view of the shared jobstore; the server process executes jobs)')

        from app.services.scheduler_control import get_pause_state
        state = get_pause_state()
        if state:
            click.echo(f"  Scheduled execution: PAUSED since {state.get('since')} "
                       f"(via {state.get('source')}); resume with `flask scheduler-start`")
        else:
            click.echo('  Scheduled execution: active')
        
        if scheduler.scheduler and scheduler.scheduler.running:
            jobs = scheduler.get_scheduled_jobs()
            click.echo(f'  Scheduled Jobs: {len(jobs)}')
            
            for job in jobs:
                click.echo(f'    - {job["name"]} (ID: {job["job_id"]})')
                click.echo(f'      Next Run: {job["next_run_time"]}')
                click.echo(f'      Trigger: {job["trigger"]}')
        else:
            click.echo('  Scheduler is not running')
            
    except Exception as e:
        click.echo(f'Error checking scheduler status: {e}', err=True)
        raise click.Abort()


@click.command('scheduler-start')
@with_appcontext
def scheduler_start_command():
    """Resume scheduled agent runs server-wide (undoes scheduler-stop)."""
    try:
        from app.services.scheduler_control import get_pause_state, set_paused

        if get_pause_state() is None:
            click.echo('Scheduled execution is already running.')
            return
        set_paused(False, source='cli')
        click.echo('Scheduled execution resumed. Agents run again at their next scheduled time.')

    except Exception as e:
        click.echo(f'Error resuming scheduled execution: {e}', err=True)
        raise click.Abort()


@click.command('scheduler-stop')
@with_appcontext
def scheduler_stop_command():
    """Pause scheduled agent runs server-wide until scheduler-start.

    Takes effect for every process using this database, including a running
    server, and persists across restarts. Manual runs from the UI still work.
    """
    try:
        from app.services.scheduler_control import get_pause_state, set_paused

        state = get_pause_state()
        if state is not None:
            click.echo(f"Scheduled execution is already paused (since {state.get('since')}).")
            return
        set_paused(True, source='cli')
        click.echo('Scheduled execution paused. Scheduled runs will be skipped until '
                   '`flask scheduler-start`.')

    except Exception as e:
        click.echo(f'Error pausing scheduled execution: {e}', err=True)
        raise click.Abort()


@click.command('migrate-scheduler-jobs')
@with_appcontext
def migrate_scheduler_jobs_command():
    """Migrate scheduled jobs from SQLite (jobs.db) to PostgreSQL."""
    import os
    import sqlite3
    try:
        # Check if old jobs.db exists
        if not os.path.exists('jobs.db'):
            click.echo('No jobs.db file found. Nothing to migrate.')
            return

        # Backup the file first
        import shutil
        backup_file = 'jobs.db.backup'
        shutil.copy2('jobs.db', backup_file)
        click.echo(f'Created backup: {backup_file}')

        # Connect to SQLite database
        conn = sqlite3.connect('jobs.db')
        cursor = conn.cursor()

        # Check if apscheduler_jobs table exists
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='apscheduler_jobs'")
        if not cursor.fetchone():
            click.echo('No apscheduler_jobs table found in jobs.db')
            conn.close()
            return

        # Get all scheduled jobs
        cursor.execute('SELECT id, next_run_time, job_state FROM apscheduler_jobs')
        jobs = cursor.fetchall()
        conn.close()

        if not jobs:
            click.echo('No scheduled jobs found in jobs.db')
            return

        click.echo(f'Found {len(jobs)} scheduled job(s) in SQLite database')

        # Parse job IDs from scheduler job names (format: "job_<id>")
        from app.scheduler import scheduler
        from app.models import Job

        migrated = 0
        failed = 0

        for job_id_str, next_run, job_state in jobs:
            try:
                # Extract Muninn job ID from scheduler job ID (format: "job_<id>")
                if job_id_str.startswith('job_'):
                    muninn_job_id = int(job_id_str[4:])

                    # Get job from database
                    job = db.session.query(Job).get(muninn_job_id)
                    if job and job.schedule_enabled and job.schedule_cron:
                        # Re-schedule the job using the scheduler
                        success = scheduler.schedule_job(
                            muninn_job_id,
                            job.schedule_cron,
                            replace_existing=True
                        )
                        if success:
                            click.echo(f'  ✓ Migrated job {muninn_job_id}: {job.name}')
                            migrated += 1
                        else:
                            click.echo(f'  ✗ Failed to migrate job {muninn_job_id}: {job.name}')
                            failed += 1
                    else:
                        click.echo(f'  - Skipped job {muninn_job_id} (not found or not enabled)')
                else:
                    click.echo(f'  - Skipped scheduler job {job_id_str} (unknown format)')
            except Exception as e:
                click.echo(f'  ✗ Error migrating {job_id_str}: {e}')
                failed += 1

        click.echo(f'\nMigration complete:')
        click.echo(f'  Migrated: {migrated}')
        click.echo(f'  Failed: {failed}')
        click.echo(f'\nBackup saved to: {backup_file}')
        click.echo(f'Original jobs.db can be safely deleted after verification.')

    except Exception as e:
        click.echo(f'Error during migration: {e}', err=True)
        raise click.Abort()


@click.command('encrypt-credentials')
@with_appcontext
def encrypt_credentials_command():
    """Encrypt existing plain-text credentials in job configurations."""
    try:
        from app.models import Job
        from app.utils.encryption import ConfigEncryption

        click.echo('Encrypting credentials in job configurations...')

        jobs = db.session.query(Job).all()
        encrypted_count = 0
        skipped_count = 0

        for job in jobs:
            # Get sensitive fields for this job type
            sensitive_fields = ConfigEncryption.SENSITIVE_FIELDS.get(job.job_type, [])

            if not sensitive_fields:
                skipped_count += 1
                continue

            # Check if any sensitive fields need encryption
            needs_encryption = False
            for field in sensitive_fields:
                if field in job.config and job.config[field]:
                    if not ConfigEncryption.is_encrypted(job.config[field]):
                        needs_encryption = True
                        break

            if needs_encryption:
                # Encrypt the config
                job.config = ConfigEncryption.encrypt_config(job.job_type, job.config)
                encrypted_count += 1
                click.echo(f'  ✓ Encrypted job {job.id}: {job.name} ({job.job_type})')
            else:
                skipped_count += 1

        # Commit changes
        db.session.commit()

        click.echo(f'\nEncryption complete:')
        click.echo(f'  Encrypted: {encrypted_count} job(s)')
        click.echo(f'  Skipped: {skipped_count} job(s) (no sensitive fields or already encrypted)')
        click.echo(f'  Total: {len(jobs)} job(s)')

    except Exception as e:
        db.session.rollback()
        click.echo(f'Error encrypting credentials: {e}', err=True)
        raise click.Abort()


@click.command('migrate-credentials')
@click.option('--dry-run', is_flag=True, help='Preview changes without applying')
@click.option('--agent-id', type=int, help='Migrate specific agent only')
@with_appcontext
def migrate_credentials_command(dry_run, agent_id):
    """Migrate plaintext credentials from agent configs to encrypted credential vault.

    This command scans agent configurations for plaintext credential values
    (passwords, API keys, tokens, etc.), creates encrypted Credential records,
    and updates the agent configs to use {{credential:name}} references.
    """
    try:
        from app.models import Job, User
        from app.services.credential_service import CredentialService
        from app.utils.encryption import ConfigEncryption
        import re

        # Patterns to detect secret fields
        SECRET_FIELD_PATTERNS = [
            'password', 'passwd', 'pwd',
            'api_key', 'apikey', 'api_token', 'token',
            'secret', 'credential', 'credentials',
            'auth', 'authorization', 'auth_token',
            'access_key', 'private_key'
        ]

        if dry_run:
            click.echo('🎭 DRY RUN MODE - No changes will be made\n')

        click.echo('🔍 Scanning agents for plaintext credentials...\n')

        # Query agents
        query = db.session.query(Job)
        if agent_id:
            query = query.filter_by(id=agent_id)

        agents = query.all()
        migrated_count = 0
        skipped_count = 0
        total_creds_created = 0

        for agent in agents:
            user = db.session.query(User).get(agent.user_id)
            if not user:
                click.echo(f'⚠️  Agent {agent.id}: User not found, skipping')
                skipped_count += 1
                continue

            # Find secret fields in config
            secrets_found = []

            def find_secrets(obj, path=''):
                """Recursively search for credential-like fields"""
                if isinstance(obj, dict):
                    for key, value in obj.items():
                        current_path = f"{path}.{key}" if path else key

                        # Check if key matches secret pattern
                        key_lower = key.lower()
                        if any(pattern in key_lower for pattern in SECRET_FIELD_PATTERNS):
                            # Check if value is a non-empty string and not already a credential reference
                            if isinstance(value, str) and value and not value.startswith('{{credential:'):
                                secrets_found.append((current_path, key, value))
                                continue

                        # Recurse for nested objects
                        find_secrets(value, current_path)
                elif isinstance(obj, list):
                    for i, item in enumerate(obj):
                        find_secrets(item, f"{path}[{i}]")

            find_secrets(agent.config)

            if not secrets_found:
                continue

            click.echo(f'📋 Agent {agent.id} ({agent.name}) - User: {user.username}')
            click.echo(f'   Found {len(secrets_found)} potential credential(s):')

            service = CredentialService()
            new_config = json.loads(json.dumps(agent.config))  # Deep copy

            for path, key, value in secrets_found:
                # Generate credential name
                # Replace dots and brackets to make valid credential name
                safe_path = re.sub(r'[.\[\]]', '_', path)
                cred_name = f"agent_{agent.id}_{safe_path}".lower()

                # Truncate if too long
                if len(cred_name) > 90:
                    cred_name = cred_name[:90]

                # Mask value for display
                masked_value = ConfigEncryption.mask_credential_value(value)

                click.echo(f'   - {path}: {masked_value}')

                if not dry_run:
                    # Create credential
                    try:
                        existing = service.get_credential(user.id, cred_name)
                        if existing:
                            click.echo(f'      ⚠️  Credential "{cred_name}" already exists, skipping')
                            # Still update config to reference it
                            new_config = update_config_value(new_config, path, f"{{{{credential:{cred_name}}}}}")
                        else:
                            service.create_credential(
                                user_id=user.id,
                                name=cred_name,
                                value=value,
                                description=f"Migrated from agent {agent.id} ({agent.name}) - field: {path}"
                            )
                            total_creds_created += 1

                            # Update config
                            new_config = update_config_value(new_config, path, f"{{{{credential:{cred_name}}}}}")

                            click.echo(f'      → Created credential: {cred_name}')
                    except Exception as e:
                        click.echo(f'      ❌ Error: {e}')
                else:
                    click.echo(f'      [DRY RUN] Would create credential: {cred_name}')

            if not dry_run and secrets_found:
                # Update agent config
                agent.config = new_config
                db.session.commit()
                migrated_count += 1
                click.echo(f'   ✅ Agent config updated\n')
            elif dry_run:
                click.echo(f'   [DRY RUN] Would create {len(secrets_found)} credential(s)\n')

        click.echo(f'\n{"🎭 DRY RUN COMPLETE" if dry_run else "✅ MIGRATION COMPLETE"}')
        click.echo(f'Agents migrated: {migrated_count}')
        if not dry_run:
            click.echo(f'Credentials created: {total_creds_created}')
        click.echo(f'Agents skipped: {skipped_count}')

        if dry_run:
            click.echo('\nRun without --dry-run to apply changes')

    except Exception as e:
        db.session.rollback()
        click.echo(f'Error during migration: {e}', err=True)
        raise click.Abort()


def update_config_value(config, path, new_value):
    """Update a nested config value given a path like 'headers.Authorization' or 'items[0].key'"""
    import re

    # Parse path into parts
    parts = []
    for part in re.split(r'\.|\[|\]', path):
        if part:
            # Try to convert to int for array indices
            try:
                parts.append(int(part))
            except ValueError:
                parts.append(part)

    # Navigate to parent and update
    current = config
    for part in parts[:-1]:
        current = current[part]

    current[parts[-1]] = new_value
    return config


def register_commands(app):
    """Register CLI commands with the Flask app."""
    app.cli.add_command(init_db_command)
    app.cli.add_command(seed_db_command)
    app.cli.add_command(reset_db_command)
    app.cli.add_command(db_status_command)
    app.cli.add_command(create_user_command)
    app.cli.add_command(scheduler_status_command)
    app.cli.add_command(scheduler_start_command)
    app.cli.add_command(scheduler_stop_command)
    app.cli.add_command(migrate_scheduler_jobs_command)
    app.cli.add_command(encrypt_credentials_command)
    app.cli.add_command(migrate_credentials_command) 