"""Service LatentSync (ByteDance) — exécuté avec le Python de l'environnement LatentSync, dans son dossier.

Ne retouche que la zone de la bouche d'une vidéo existante pour la caler sur l'audio.
Le modèle est chargé une seule fois ; les travaux arrivent en JSON (un par ligne) sur stdin :
  {"video": "...mp4", "audio": "...wav", "out": "...mp4", "version": "1.6"|"1.5", "steps": 20, "guidance": 1.5, "seed": 1247}
Sorties : « @@PROGRESS {json} », puis « @@DONE {json} » ou « @@FAILED {json} ».
"""
import json
import os
import sys
import time
import traceback

REPO = os.getcwd()
sys.path.insert(0, REPO)
_pipes = {}


def emit(tag, **kw):
    print(f"@@{tag} " + json.dumps(kw, ensure_ascii=False), flush=True)


def get_pipe(version):
    if version in _pipes:
        return _pipes[version]
    import torch
    _pipes.clear()
    torch.cuda.empty_cache()
    from omegaconf import OmegaConf
    from diffusers import AutoencoderKL, DDIMScheduler
    from latentsync.models.unet import UNet3DConditionModel
    from latentsync.pipelines.lipsync_pipeline import LipsyncPipeline
    from latentsync.whisper.audio2feature import Audio2Feature
    t0 = time.time()
    cfg = OmegaConf.load("configs/unet/stage2_512.yaml" if version == "1.6" else "configs/unet/stage2.yaml")
    dtype = torch.float16 if torch.cuda.is_available() and torch.cuda.get_device_capability()[0] > 7 else torch.float32
    scheduler = DDIMScheduler.from_pretrained("configs")
    whisper = "checkpoints/whisper/small.pt" if cfg.model.cross_attention_dim == 768 else "checkpoints/whisper/tiny.pt"
    audio_encoder = Audio2Feature(model_path=whisper, device="cuda", num_frames=cfg.data.num_frames,
                                  audio_feat_length=cfg.data.audio_feat_length)
    vae = AutoencoderKL.from_pretrained("stabilityai/sd-vae-ft-mse", torch_dtype=dtype)
    vae.config.scaling_factor = 0.18215
    vae.config.shift_factor = 0
    unet, _ = UNet3DConditionModel.from_pretrained(OmegaConf.to_container(cfg.model),
                                                   f"checkpoints/latentsync_unet_{version}.pt", device="cpu")
    unet = unet.to(dtype=dtype)
    pipe = LipsyncPipeline(vae=vae, audio_encoder=audio_encoder, unet=unet, scheduler=scheduler).to("cuda")
    try:
        from DeepCache import DeepCacheSDHelper          # accélération documentée par ByteDance
        helper = DeepCacheSDHelper(pipe=pipe)
        helper.set_params(cache_interval=3, cache_branch_id=0)
        helper.enable()
    except Exception:
        pass
    emit("PROGRESS", step="loaded", version=version, seconds=round(time.time() - t0, 1))
    _pipes[version] = (pipe, cfg, dtype)
    return _pipes[version]


def run(job):
    from accelerate.utils import set_seed
    pipe, cfg, dtype = get_pipe(job.get("version", "1.6"))
    set_seed(int(job.get("seed", 1247)))
    t0 = time.time()
    tmp = job.get("temp") or os.path.join(REPO, "temp_job")
    pipe(video_path=job["video"], audio_path=job["audio"], video_out_path=job["out"],
         num_frames=cfg.data.num_frames, num_inference_steps=int(job.get("steps", 20)),
         guidance_scale=float(job.get("guidance", 1.5)), weight_dtype=dtype,
         width=cfg.data.resolution, height=cfg.data.resolution,
         mask_image_path=cfg.data.mask_image_path, temp_dir=tmp)
    return {"seconds": round(time.time() - t0, 1)}


def main():
    emit("READY")
    for line in sys.stdin:           # stdin fermé (appli fermée) -> le service s'arrête
        line = line.strip()
        if not line:
            continue
        try:
            job = json.loads(line)
            if job.get("mode") == "ping":
                emit("DONE")
                continue
            emit("DONE", **run(job))
        except Exception as e:
            msg = str(e)
            oom = "out of memory" in msg.lower()
            if oom:
                try:
                    import torch
                    _pipes.clear()
                    torch.cuda.empty_cache()
                except Exception:
                    pass
            emit("FAILED", error=msg[:800], oom=oom, trace=traceback.format_exc()[-2000:])
    os._exit(0)


if __name__ == "__main__":
    main()
