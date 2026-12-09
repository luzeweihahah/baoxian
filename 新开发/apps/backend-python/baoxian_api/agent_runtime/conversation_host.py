"""Read and resume the pinned Hermes native transcript for the insurance service."""

from datetime import datetime
import logging

from .hermes_host import run_hermes


_LOG = logging.getLogger(__name__)


def prepare_conversation_home(home):
    home.mkdir(parents=True, exist_ok=True)
    try:
        with (home / 'config.yaml').open('x', encoding='utf-8') as config:
            config.write(
                "tools:\n  tool_search:\n    enabled: 'off'\n"
                "auxiliary:\n  title_generation:\n    enabled: false\n"
            )
    except FileExistsError:
        pass


class HermesSessions:
    def __init__(self, home):
        self.home = home

    def new_id(self):
        from session_rules.session_ids import new_session_id

        return new_session_id(datetime.now())

    def list_ids(self):
        from hermes_constants import set_hermes_home_override
        from persistence_assembly import open_persistence, profile_scope
        from persistence.conversation.sessions import SessionOrder, SessionQuery, SessionWindow

        query = SessionQuery(order=SessionOrder.LAST_ACTIVE, project_compression_tips=False)
        with set_hermes_home_override(self.home), open_persistence(profile_scope(home=self.home), eager=True) as store:
            return [str(entry.session.session_id) for entry in
                    store.sessions.list_sessions(query, SessionWindow(limit=None), compact_rows=True)]

    def history(self, session_id, checkpoint):
        from hermes_constants import set_hermes_home_override
        from persistence_assembly import open_persistence, profile_scope
        from persistence.conversation.messages import ConversationRequest

        with set_hermes_home_override(self.home), open_persistence(profile_scope(home=self.home), eager=True) as store:
            rows = store.messages.read_conversation(session_id, ConversationRequest(include_row_ids=True))
        turns = {}
        message = None
        answer = None
        for row in rows:
            if row.row_id > checkpoint:
                break
            if row.role == 'user':
                if answer:
                    turns[answer[0]] = answer[1]
                message = row.as_openai_message()['content']
                answer = None
            elif row.role == 'assistant' and message is not None:
                assistant = row.as_openai_message()
                content = assistant.get('content')
                if isinstance(content, str) and content and not assistant.get('tool_calls'):
                    answer = (row.row_id, {'message': message, 'answer': content})
        if answer:
            turns[answer[0]] = answer[1]
        return turns


def conversation_runner(load_config, home):
    def run(message, instructions, session_id, turn_id, checkpoint, tools, *, stream=None):
        from hermes_constants import set_hermes_home_override
        from persistence_assembly import open_persistence, profile_scope
        from persistence.conversation.messages import ConversationRequest, NewMessage, ReplaceMode

        # Bind in the worker that runs Hermes so its configuration and diagnostics
        # follow the same profile as the explicit transcript store.
        with set_hermes_home_override(home), open_persistence(profile_scope(home=home), eager=True) as store:
            config = load_config()
            config['skip_background_review'] = True
            # The API supplies its own store and identity for every turn.
            for key in ('session_db', 'persistence', 'session_id', 'parent_session_id'):
                config.pop(key, None)

            raw = ConversationRequest(include_row_ids=True)
            replay = ConversationRequest(repair_alternation=True, include_row_ids=True)
            session = store.sessions.get(session_id)
            if session is None and checkpoint:
                raise RuntimeError('Hermes session is missing for a completed turn')
            if session is not None:
                current = store.messages.read_conversation(session_id, raw)
                prefix = [row for row in current if row.row_id <= checkpoint]
                if checkpoint and (not prefix or prefix[-1].row_id != checkpoint):
                    raise RuntimeError('Hermes transcript no longer contains the completed turn checkpoint')
                if len(prefix) != len(current):
                    # Ignore the unfinished suffix after a crash or provider failure. The kept rows
                    # retain their original IDs under ARCHIVE_DROPPED.
                    store.messages.replace_transcript(
                        session_id, [NewMessage.from_live(row.as_openai_message()) for row in prefix],
                        ReplaceMode.ARCHIVE_DROPPED,
                    )
                if session.ended_at is not None:
                    store.sessions.reopen(session_id)
                history = [row.as_openai_message() for row in store.messages.read_conversation(session_id, replay)]
            else:
                history = []

            report = run_hermes(message, instructions, config, turn_id, tools,
                                session=(store, session_id), conversation_history=history, stream=stream)
            answer = report['turn'].get('final_response')
            if report['status'] != 'completed' or not answer or report['cleanup']['agent_closed'] is not True:
                _LOG.warning('Hermes 未完成回合 %s (%s)', turn_id, report['turn'].get('turn_exit_reason', report['status']))
                return {'status': report['status'] if report['status'] != 'completed' else 'failed'}
            rows = store.messages.read_conversation(session_id, raw)
            if not rows or rows[-1].row_id <= checkpoint or rows[-1].role != 'assistant':
                raise RuntimeError('Hermes did not persist the completed turn')
            return dict(status='completed', answer=answer, checkpoint=rows[-1].row_id)

    return run
