from conftest import Lab


async def test_a_pinned_tool_runs_on_files(lab: Lab):
    ran = (
        await lab.context.executables().tool("word-count").run(files={"a.txt": b"a b"})
    )
    assert ran.exit_code == 0 and ran.files == {"count.txt": b"2"}
    assert any(
        op == "executables:run:word-count" and status.startswith("ok")
        for _, op, status in lab.capture.frames
    )
