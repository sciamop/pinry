from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0010_auto_20210311_1521'),
    ]

    operations = [
        migrations.CreateModel(
            name='PinEmbedding',
            fields=[
                ('pin', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, primary_key=True,
                                             related_name='embedding', serialize=False, to='core.Pin')),
                ('model', models.CharField(max_length=64)),
                ('vec', models.BinaryField()),
                ('created', models.DateTimeField(auto_now_add=True)),
            ],
        ),
    ]
