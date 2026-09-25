import asyncio
import edge_tts
import os

text = "Wait until you hear what this professor reveals! You will not believe this!"
voices = [
    ("Andrew", "en-US-AndrewMultilingualNeural", "+25%", "+0Hz"),
    ("Brian", "en-US-BrianMultilingualNeural", "+25%", "+0Hz"),
    ("Christopher", "en-US-ChristopherNeural", "+25%", "+0Hz"),
    ("Guy", "en-US-GuyNeural", "+25%", "+0Hz"),
]

async def main():
    for name, voice, rate, pitch in voices:
        out_name = f"test_{name}.mp3"
        comm = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch)
        await comm.save(out_name)
        print(f"Generated {out_name} ({os.path.getsize(out_name)} bytes)")

if __name__ == "__main__":
    asyncio.run(main())
