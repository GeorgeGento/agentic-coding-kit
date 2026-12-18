# Database query: step by step

Follow these in order. Do not skip step 1 and do not open `.env`.

## 1. Find how the app loads its config and connects

Search the code, not the secret files. What to search for:

| Stack | Search for | You are looking for |
| --- | --- | --- |
| NestJS | `ConfigModule.forRoot`, `registerAs(`, `MongooseModule.forRoot`, `TypeOrmModule.forRoot`, `PrismaService` | the config module and the module that builds the connection |
| Plain Node | `dotenv`, `process.env.`, `mongoose.connect(`, `new MongoClient(`, `new Pool(`, `createConnection(`, `knex(` | one file that reads the env and exports a config object or a client |
| Prisma | `schema.prisma`, `new PrismaClient(` | the exported client (it reads `DATABASE_URL` itself) |
| Python | `BaseSettings`, `load_dotenv`, `create_engine(`, `psycopg`, `pymongo.MongoClient(` | the settings object and the engine or client factory |
| Rust | `dotenvy`, `sqlx::`, `PgPool`, `mongodb::Client` | the config struct and the pool constructor |

Also check `package.json` scripts and the README for an existing console, REPL or migration command:
if the project already has one, use it instead of writing a script.

`.env.example` is safe to read. It tells you the variable names, never the values.

## 2. Write the script in the project root

Name it so it is obviously temporary, for example `tmp-db-query.ts`. It must:

1. Import the project's loader and connection code from step 1 (no copied connection strings).
2. Print the target: host and database name only.
3. Run one read with a limit.
4. Print the rows as one JSON array on stdout, and nothing else on stdout.
5. Close the connection.

### Skeleton: Node with MongoDB (Mongoose)

```ts
// tmp-db-query.ts : temporary, delete after use
import mongoose from 'mongoose';
import { loadConfig } from './src/config/load-config'; // the project's own loader (step 1)

async function main(): Promise<void> {
  const config = loadConfig();
  await mongoose.connect(config.database.uri);
  const { host, name } = mongoose.connection;
  console.error(`target: host=${host} db=${name}`); // stderr: stdout stays pure JSON
  const rows = await mongoose.connection.collection('users').find({}).limit(20).toArray();
  console.log(JSON.stringify(rows));
  await mongoose.disconnect();
}

main().catch((error) => {
  console.error(error instanceof Error ? error.message : error);
  process.exit(1);
});
```

### Skeleton: Node with SQL (`pg`)

```ts
// tmp-db-query.ts : temporary, delete after use
import { Pool } from 'pg';
import { loadConfig } from './src/config/load-config'; // the project's own loader (step 1)

async function main(): Promise<void> {
  const { database } = loadConfig();
  const pool = new Pool(database);
  console.error(`target: host=${database.host} db=${database.database}`);
  const { rows } = await pool.query('SELECT id, status, created_at FROM orders ORDER BY id DESC LIMIT $1', [20]);
  console.log(JSON.stringify(rows));
  await pool.end();
}

main().catch((error) => {
  console.error(error instanceof Error ? error.message : error);
  process.exit(1);
});
```

In a NestJS app, prefer a standalone application context
(`NestFactory.createApplicationContext(AppModule)`), then `app.get(<the connection or repository token>)`:
it uses exactly the wiring the app uses. Close it with `app.close()`.

Rules for the query itself:

- Select only the columns you need. Avoid `SELECT *` on tables with personal data.
- Parameters, never string concatenation.
- Always a limit. Counting is cheaper than listing: prefer `COUNT(*)` / `countDocuments()` when a number answers the question.

## 3. Run it through the redactor

```sh
npx tsx tmp-db-query.ts | python ~/.agent-workflows/bin/redact.py rows
```

Use the project's own runner (`ts-node`, `tsx`, `node`, `python`) as its scripts do. The `target:` line
appears on stderr; read it before trusting the result. If the target is not the database you meant
(wrong host, a production name), stop and tell the user.

If the redactor prints `input is not JSON`, the script printed something else on stdout (a log line, a
banner). Send logs to stderr and run again. Never drop the redactor to "see what is wrong".

## 4. Writes (only when the user asked)

1. First run: the script prints the target and **what would change** (the filter, the row count, three
   sample ids). It changes nothing.
2. Show that to the user and wait for an explicit go.
3. Second run: apply, inside a transaction where the database has them, and print the affected count.

Never run `DROP`, `TRUNCATE`, an unfiltered `DELETE`/`UPDATE`, or a flush on your own.

## 5. Clean up

Delete the script. Report the target line, the query, the row count and the masked result.
