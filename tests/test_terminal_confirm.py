"""The terminal confirmation of `freefall run --live`: what counts as a yes."""
import asyncio
import os
from contextlib import contextmanager

from freefall.commands import parse_line
from freefall.safety.gate import TerminalAnswers, Verdict, terminal_confirm

COMMAND = parse_line("- press cmd + delete")
VERDICT = Verdict("confirm", "irreversible key combo")


@contextmanager
def terminal():
    """A terminal the test types into: (type, answers)."""
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "r") as stream:
        try:
            yield (lambda text: os.write(write_fd, text.encode())), TerminalAnswers(stream)
        finally:
            os.close(write_fd)  # end of input: the reader thread ends


async def ask(answers, timeout=2.0):
    return await terminal_confirm(COMMAND, VERDICT, answers=answers, timeout=timeout)


async def answer_after(type_, text, delay=0.15):
    await asyncio.sleep(delay)  # after the question is on screen
    type_(text)


def test_only_y_or_yes_typed_after_the_question_runs_the_command(capsys):
    async def run(text):
        with terminal() as (type_, answers):
            return (await asyncio.gather(ask(answers), answer_after(type_, text)))[0]

    assert [asyncio.run(run(text)) for text in ("y\n", "yes\n", " Y \n")] == [True, True, True]
    assert [asyncio.run(run(text)) for text in ("\n", "n\n", "no\n", "yeah\n", "y y\n")] == [False] * 5
    assert "[confirm] press cmd+delete  (irreversible key combo). Run it? [y/N]" in capsys.readouterr().out


def test_an_unanswered_question_does_not_swallow_the_answer_to_the_next_one(capsys):
    """After a timeout the old prompt kept reading: it ate the next line, so a
    typed "y" answered a question nobody was asking and the real one got "no"."""
    async def run():
        with terminal() as (type_, answers):
            first = await ask(answers, timeout=0.3)  # the user is away
            second, _ = await asyncio.gather(ask(answers), answer_after(type_, "y\n"))
            return first, second

    assert asyncio.run(run()) == (False, True)
    assert "no answer: not run" in capsys.readouterr().out


def test_a_line_typed_before_the_question_is_shown_does_not_answer_it(capsys):
    async def run():
        with terminal() as (type_, answers):
            assert await ask(answers, timeout=0.3) is False
            type_("y\n")  # a late yes to the question that already gave up
            async with asyncio.timeout(5):
                while answers.typed_ahead() == 0:  # until the terminal has read it: it was typed before the next question
                    await asyncio.sleep(0.01)
            return await ask(answers, timeout=0.3)

    assert asyncio.run(run()) is False
    assert "ignoring what was typed before this question" in capsys.readouterr().out  # and the user is told


def test_when_input_ends_every_question_is_a_no_and_nothing_waits():
    async def run():
        read_fd, write_fd = os.pipe()
        os.close(write_fd)  # stdin is closed or redirected from /dev/null
        with os.fdopen(read_fd, "r") as stream:
            answers = TerminalAnswers(stream)
            loop = asyncio.get_running_loop()
            start = loop.time()
            results = [await ask(answers, timeout=30), await ask(answers, timeout=30)]
            return results, loop.time() - start

    results, took = asyncio.run(run())
    assert results == [False, False] and took < 2


def test_a_waiting_question_can_be_cancelled():
    """Esc twice cancels the run while a question is open; nothing is left reading."""
    async def run():
        with terminal() as (type_, answers):
            question = asyncio.create_task(ask(answers, timeout=30))
            await asyncio.sleep(0.1)
            question.cancel()
            await asyncio.gather(question, return_exceptions=True)
            # the next question still gets its own answer
            return question.cancelled(), (await asyncio.gather(ask(answers), answer_after(type_, "y\n")))[0]

    assert asyncio.run(run()) == (True, True)
