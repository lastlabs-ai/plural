# arena-shared-sim

arena-shared's two Tasks on a simulated market, offline. Every Trial trades one
simulated account, `arena-shared-sim`, kept in a file with a lock under the system's
temporary folder, so Trials in separate processes share it as they would share a paper
account. All of them see one market. Each Trial's ledger starts with the allocation
and is valued from its own fills, as in arena-shared.

Like a paper account, the simulated one outlives a run: each new Trial opens a new
ledger in it. Delete `plural-live-trading/arena-shared-sim.json` from the temporary
folder to start the account over. It needs the local Runtime, where every Trial runs
on this machine.

It ranks on `portfolio_usd`, each ledger's value.
